"""Experimental live change-only persistence for candle-based indicators #2–5.

This is the transactional materializer, not a polling loop or an acquirer.
The caller owns a coherent delayed journal prefix, validated local source
observations and the merged event schedule. Input changes are published at
actual observation times, not retrospectively at their provider timestamps.
Only complete committed batches are visible to readers. An interrupted or
failed owner cannot append again; explicit recovery is a subsequent milestone.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3

from .history_stats import PreparedBaseline
from .indicator_candle_series import (
    candle_configuration, _candidate_rows, _change_key, CandleSeriesPoint,
)
from .indicator_core import INDICATOR_DEFINITIONS, IndicatorResult
from .indicator_history_reference import baseline_matches
from .indicator_live_source import event_identity
from .indicator_series_store import _hash, _json, _metadata, _put, _time, _us
from .incremental_quote_engine import IncrementalQuoteEngine, VOLUME_TARGETS
from .observation_overlay import ET, OHLCV_INTERVAL, ObservationOverlayOHLCVCache, _cache_payload
from .quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent

APPLICATION_ID = 0x4d42434c  # MBCL: separate from immutable MBCS and quote MBIL
SCHEMA_VERSION = 1
CONTRACT = "live-candle-indicator-change-series-v1"
REFERENCE_POLICY = "actual_local_input_observation_no_backdating_v1"
SCHEDULE = "journal_then_observed_input_then_completed_boundary_v1"

SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE events(
    event_no INTEGER PRIMARY KEY,event_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,evaluated_us INTEGER NOT NULL,observed_us INTEGER NOT NULL,
    source_hash TEXT NOT NULL,input_payload TEXT NOT NULL,
    evaluated_symbols TEXT NOT NULL,candidate_points INTEGER NOT NULL,
    point_count INTEGER NOT NULL,points_sha256 TEXT NOT NULL
);
CREATE INDEX events_time ON events(evaluated_us,event_no);
CREATE TABLE points(
    event_no INTEGER NOT NULL REFERENCES events(event_no),
    symbol TEXT NOT NULL,definition_id TEXT NOT NULL,
    value CHECK(value IS NULL OR typeof(value) IN ('integer','real')),
    status TEXT NOT NULL CHECK(status IN ('ready','partial','waiting','unavailable')),
    through_us INTEGER,reason TEXT NOT NULL,
    tier TEXT NOT NULL CHECK(tier IN ('outside_uni','uni','focus','hot')),
    provenance TEXT NOT NULL,
    PRIMARY KEY(event_no,symbol,definition_id)
) WITHOUT ROWID;
CREATE INDEX points_series ON points(symbol,definition_id,event_no);
"""


def live_candle_configuration(**kwargs):
    config = candle_configuration(**kwargs)
    config.update(contract=CONTRACT, reference_policy=REFERENCE_POLICY, schedule=SCHEDULE)
    return config


def _validate_config(config):
    if config != live_candle_configuration(
        session_date=date.fromisoformat(config["session_date"]),
        session_open=_time(config["opening_us"]),session_close=_time(config["closing_us"]),
        symbols=config["symbols"],source_identity=config["source_identity"],
        implementation_identity=config["implementation_identity"],
    ):
        raise ValueError("Invalid live candle indicator configuration")


@dataclass(frozen=True, slots=True)
class CandleInputObservation:
    """A validated local lookup result, observed after the read completed.

    A missing/invalid source is explicitly represented by None, not an
    assumed zero. A source error is retained in the ledger; a candle read
    error invalidates the previous candle snapshot rather than silently
    falling back to it. The future source adapter validates raw evidence.
    """
    symbol: str
    kind: str
    observed_at: datetime
    cache: ObservationOverlayOHLCVCache | None = None
    baseline: PreparedBaseline | None = None
    error: str | None = None

    def payload(self):
        return {
            "symbol":self.symbol,"kind":self.kind,"observed_us":_us(self.observed_at),
            "cache":_cache_payload(self.cache) if self.cache is not None else None,
            "baseline":self.baseline.to_dict() if self.baseline is not None else None,
            "error":self.error,
        }


@dataclass(frozen=True, slots=True)
class CandleBoundary:
    at: datetime


def _reader(path):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
            raise ValueError("Not a live candle indicator database")
        meta = _metadata(db)
        _validate_config(meta["configuration"])
        return db
    except BaseException:
        db.close()
        raise


class LiveCandleSeries:
    """One exclusive new file, one engine, atomic bounded publication batches."""

    def __init__(self,path,*,config):
        self.path = Path(path).resolve()
        self.config = json.loads(_json(config))
        _validate_config(self.config)
        self.day = date.fromisoformat(self.config["session_date"])
        self.selected = set(self.config["symbols"])
        self.engine = IncrementalQuoteEngine(
            session_date=self.day,session_open=_time(self.config["opening_us"]),
            session_close=_time(self.config["closing_us"]),
            active_targets=VOLUME_TARGETS,live_mode=True,
        )
        self.next_boundary = self.engine.opening + OHLCV_INTERVAL
        self.prefix = []  # only journal event identities, not local clock/input events
        self.latest = {}
        self.last_key = None
        self.last_observed_us = None
        self.event_count = self.evaluation_count = self.point_count = 0
        self.failed = False
        self.db = None
        with self.path.open("xb"):
            pass
        try:
            self.db = sqlite3.connect(self.path,timeout=2)
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower()!="wal":
                raise ValueError("Live candle database requires WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.db.executescript(SCHEMA)
            _put(self.db,"configuration",self.config)
            self.db.commit()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def _input(self,item,instant):
        if (item.symbol not in self.selected or item.symbol not in self.engine.tracked_symbols
                or item.kind not in ("candle","history")
                or (item.error is not None and not isinstance(item.error,str))):
            raise ValueError("Unexpected live input symbol, kind or error")
        if item.kind == "candle":
            if item.baseline is not None or (item.error is not None and item.cache is not None):
                raise ValueError("Incompatible candle observation fields")
            cache = item.cache
            if cache is not None:
                if (not isinstance(cache,ObservationOverlayOHLCVCache)
                        or cache.symbol != item.symbol or cache.session_date != self.day
                        or cache.source != "schwabdev.Client.price_history"
                        or cache.acquired_at_utc > instant
                        or cache.request_end_et > cache.acquired_at_utc
                        or any(b.end_et > cache.request_end_et
                               or b.available_at_utc > cache.acquired_at_utc for b in cache.candles)):
                    raise ValueError("Noncausal or mismatched live candle observation")
            self.engine.update_candle_volume(item.symbol,cache,at=instant)
        else:
            if item.cache is not None or (item.error is not None and item.baseline is not None):
                raise ValueError("Incompatible history observation fields")
            baseline = item.baseline
            if baseline is not None and (
                not isinstance(baseline,PreparedBaseline)
                or baseline.prepared_at_utc > instant
                or not baseline_matches(baseline,symbol=item.symbol,session_date=self.day,
                    bounds=(self.engine.opening,self.engine.closing))
            ):
                raise ValueError("Noncausal or mismatched live history observation")
            self.engine.update_history_reference(item.symbol,baseline,at=instant,error=item.error)
        return item.payload()

    def _append(self,item,observed_us):
        journal = isinstance(item,(MembershipRevisionEvent,QuoteAcquisitionEvent))
        if journal:
            instant = item.available_at_utc
            eid,stamp,source_hash = event_identity(item)
            eid = "journal:"+eid
            kind = "membership" if isinstance(item,MembershipRevisionEvent) else "quote"
            rank = 0
        elif isinstance(item,CandleInputObservation):
            instant = item.observed_at
            stamp = _us(instant)
            eid = f"input:{item.symbol}:{item.kind}:{stamp}"
            kind,rank = "input",1
        elif isinstance(item,CandleBoundary):
            instant = item.at
            stamp = _us(instant)
            eid = f"boundary:{stamp}"
            kind,rank = "boundary",2
        else:
            raise ValueError("Unknown live publication event")
        key = (stamp,rank)
        if (instant.astimezone(ET).date()!=self.day or stamp>observed_us
                or (self.last_key is not None and key<self.last_key)):
            raise ValueError("Live publication is out of causal order or in the future")
        if self.next_boundary<=self.engine.closing and instant>self.next_boundary:
            raise ValueError("Missing completed candle boundary before publication")
        payload = None
        if journal:
            affected = self.engine.apply(item)
        elif kind == "input":
            payload = self._input(item,instant)
            source_hash = _hash(payload)
            affected = (item.symbol,)
        else:
            if instant!=self.next_boundary or instant>self.engine.closing:
                raise ValueError("Unexpected completed candle boundary")
            self.next_boundary += OHLCV_INTERVAL
            source_hash = _hash((SCHEDULE,stamp))
            affected = self.engine.tracked_symbols
        symbols = sorted(self.selected & set(affected))
        seq = self.event_count+1
        rows = []
        for symbol in symbols:
            snapshot = self.engine.evaluate(symbol,at=instant)
            for row in _candidate_rows(snapshot,seq,stamp,self.day,self.selected):
                key_ = row[1:3]
                signature = _change_key(row)
                if self.latest.get(key_) != signature:
                    rows.append(row)
                    self.latest[key_] = signature
        candidates = len(symbols)*len(VOLUME_TARGETS)
        event = (seq,eid,kind,stamp,observed_us,source_hash,_json(payload),
                 _json(symbols),candidates,len(rows),_hash(rows))
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?)",event)
        self.db.executemany("INSERT INTO points VALUES(?,?,?,?,?,?,?,?,?)",rows)
        if journal:
            self.prefix.append(event_identity(item))
        self.last_key = key
        self.event_count = seq
        self.evaluation_count += len(symbols)
        self.point_count += len(rows)

    def append_batch(self,events,*,observed_at):
        """Publish 1..64 ordered events in one WAL transaction.

        The runner must not move past a cutoff until it knows the complete
        eligible journal prefix. If anything fails, the disk rolls back and
        this owner is poisoned, since its in-memory engine may have advanced.
        """
        if self.db is None or self.failed:
            raise ValueError("Live candle owner is closed or failed")
        before = self.point_count
        try:
            events = tuple(events)
            observed_us = _us(observed_at)
            if (not 1<=len(events)<=64 or observed_at.astimezone(ET).date()!=self.day
                    or (self.last_observed_us is not None and observed_us<self.last_observed_us)):
                raise ValueError("Invalid live batch size or observation time")
            self.db.execute("BEGIN IMMEDIATE")
            for item in events:
                self._append(item,observed_us)
            self.db.commit()
            self.last_observed_us = observed_us
            return self.point_count-before
        except BaseException:
            self.failed = True
            self.db.rollback()
            raise


class LiveCandleSeriesReader:
    """Committed results only. Presence of a database does not imply liveness."""

    def __init__(self,path):
        self.path = Path(path).resolve()
        with closing(_reader(self.path)):
            pass

    def summary(self):
        with closing(_reader(self.path)) as db:
            events,candidates,points,journal,inputs,boundaries,last = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(candidate_points),0),COALESCE(SUM(point_count),0),"
                "COALESCE(SUM(kind IN ('membership','quote')),0),"
                "COALESCE(SUM(kind='input'),0),COALESCE(SUM(kind='boundary'),0),"
                "MAX(evaluated_us) FROM events"
            ).fetchone()
            return {"events":events,"candidate_points":candidates,"points":points,
                    "suppressed_points":candidates-points,"journal_events":journal,
                    "input_events":inputs,"boundary_events":boundaries,
                    "last_evaluated_at_utc":_time(last).isoformat() if last is not None else None}

    def iter_series(self,symbol,target,*,start=None,end=None,latest=False):
        if target not in VOLUME_TARGETS:
            raise ValueError("Not a candle indicator target")
        definition = INDICATOR_DEFINITIONS[target]
        where = "p.symbol=? AND p.definition_id=?"
        args = [symbol,target]
        if start is not None:
            where += " AND e.evaluated_us>=?"
            args.append(_us(start))
        if end is not None:
            where += " AND e.evaluated_us<=?"
            args.append(_us(end))
        order = " DESC LIMIT 1" if latest else ""
        with closing(_reader(self.path)) as db:
            for seq,eid,at,value,status,through,reason,tier,encoded in db.execute(
                "SELECT p.event_no,e.event_id,e.evaluated_us,p.value,p.status,p.through_us,"
                "p.reason,p.tier,p.provenance FROM points p JOIN events e USING(event_no) WHERE "
                +where+" ORDER BY p.event_no"+order,args):
                yield CandleSeriesPoint(symbol,seq,eid,_time(at),tier,
                    IndicatorResult(target,definition.version,value,definition.unit,status,reason,
                                    _time(through),definition.dependencies),json.loads(encoded))

    def as_of(self,symbol,target,at):
        with closing(self.iter_series(symbol,target,end=at,latest=True)) as points:
            return next(points,None)
