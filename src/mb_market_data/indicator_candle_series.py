"""Isolated, change-only candle-indicator generations for finished sessions.

The driver supplies ordered evaluation batches and validated input evidence.
This module never acquires data, reads source journals, or changes the
existing quote-indicator stores. A generation is immutable on completion.
A failed build must be rebuilt into a new file; no in-place resume.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from .indicator_core import INDICATOR_DEFINITIONS, IndicatorResult
from .incremental_quote_engine import (
    VOLUME_TARGETS, OVERNIGHT_TURNOVER_TARGET, REGULAR_VOLUME_TARGET,
    REGULAR_TURNOVER_TARGET, RELATIVE_VOLUME_TARGET,
)
from .indicator_series_store import _json, _hash, _feed, _us, _time, _metadata, _put, STATUSES, TIERS
from .observation_overlay import ET

APPLICATION_ID = 0x4d424353  # MBCS; distinct from MBIS and MBIL
SCHEMA_VERSION = 1
CONTRACT = "candle-indicator-change-series-v1"
REFERENCE_POLICY = "retrospective_saved_evidence_not_original_live_availability"
PUBLICATION_POLICY = "changed_result_or_relevant_input_identity_v1"
KINDS = ("membership", "quote", "boundary", "input")

SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE events(
    event_no INTEGER PRIMARY KEY,event_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,evaluated_us INTEGER NOT NULL,source_hash TEXT NOT NULL,
    evaluated_symbols TEXT NOT NULL,point_count INTEGER NOT NULL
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


def candle_configuration(*,session_date,session_open,session_close,symbols,
                         source_identity,implementation_identity):
    opening, stop = _us(session_open), _us(session_close)
    selected = tuple(symbols)
    if (not isinstance(session_date,date) or isinstance(session_date,datetime)
            or opening >= stop
            or session_open.astimezone(ET).date() != session_date
            or session_close.astimezone(ET).date() != session_date
            or any(t.second or t.microsecond or t.minute % 5
                   for t in (session_open.astimezone(ET),session_close.astimezone(ET)))):
        raise ValueError("Matching aligned session bounds required")
    if (not selected or any(not isinstance(s,str) or not s or s != s.strip().upper()
                            for s in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("Select distinct canonical symbols")
    if (not isinstance(source_identity,dict) or not source_identity
            or not isinstance(implementation_identity,dict) or not implementation_identity):
        raise ValueError("Source and implementation identities are required")
    return json.loads(_json({
        "contract":CONTRACT,"session_date":str(session_date),
        "opening_us":opening,"closing_us":stop,"symbols":sorted(selected),
        "source_identity":source_identity,"implementation_identity":implementation_identity,
        "reference_policy":REFERENCE_POLICY,"publication_policy":PUBLICATION_POLICY,
        "targets":[{"definition_id":t,"version":INDICATOR_DEFINITIONS[t].version,
                    "unit":INDICATOR_DEFINITIONS[t].unit,
                    "dependencies":list(INDICATOR_DEFINITIONS[t].dependencies)}
                   for t in VOLUME_TARGETS],
    }))


def _validate_config(config):
    expected = candle_configuration(
        session_date=date.fromisoformat(config["session_date"]),
        session_open=_time(config["opening_us"]),session_close=_time(config["closing_us"]),
        symbols=config["symbols"],source_identity=config["source_identity"],
        implementation_identity=config["implementation_identity"],
    )
    if config != expected:
        raise ValueError("Invalid candle generation configuration")


def _stamp(value):
    return _time(_us(value)).isoformat() if value is not None else None


def _volume_payload(result):
    return {"value":result.value,"status":result.status,
            "through_utc":_stamp(result.through_utc),"reason":result.reason}


def _provenance(snapshot,target):
    p = {"candle_source_id":snapshot.candle_source_id,
         "candle_received_at_utc":_stamp(snapshot.candle_received_at_utc)}
    if target != REGULAR_VOLUME_TARGET:
        volume = (snapshot.candle_inputs.overnight if target == OVERNIGHT_TURNOVER_TARGET
                  else snapshot.candle_inputs.regular)
        p["volume"] = _volume_payload(volume)
    if target in (OVERNIGHT_TURNOVER_TARGET,REGULAR_TURNOVER_TARGET):
        shares = snapshot.shares_reference
        p["shares"] = {"value":shares.value,"reason":shares.reason,
                       "observed_at_utc":_stamp(shares.observed_at_utc),
                       "acquisition_id":shares.acquisition_id}
    if target == RELATIVE_VOLUME_TARGET:
        reference = snapshot.cumulative_history_reference
        baseline = reference.baseline if reference is not None else None
        point = snapshot.cumulative_history_point
        p["history"] = {
            "status":reference.status if reference is not None else None,
            "reason":reference.reason if reference is not None else None,
            "request_key":baseline.request_key if baseline is not None else None,
            "source_fingerprint":baseline.source_fingerprint if baseline is not None else None,
            "prepared_at_utc":_stamp(baseline.prepared_at_utc) if baseline is not None else None,
            "point":point.to_dict() if point is not None else None,
        }
    return p


def _change_key(row):
    # The stored row retains the exact reference at publication. Merely
    # confirming the same share count/validity does not constitute a change.
    _,_,_,value,status,through,reason,tier,encoded = row
    provenance = json.loads(encoded)
    if "shares" in provenance:
        provenance["shares"].pop("observed_at_utc")
        provenance["shares"].pop("acquisition_id")
    return _json((value,status,through,reason,tier,provenance))


def _candidate_rows(snapshot,seq,instant,day,selected):
    if (snapshot.session_date != day or _us(snapshot.evaluated_at_utc) != instant
            or snapshot.symbol not in selected or str(snapshot.tier) not in TIERS
            or snapshot.candle_inputs is None
            or set(snapshot.results) != set(VOLUME_TARGETS)):
        raise ValueError("Unexpected candle-indicator snapshot")
    for target in sorted(VOLUME_TARGETS):
        r = snapshot.results[target]
        definition = INDICATOR_DEFINITIONS[target]
        if (r.definition_id != target or r.definition_version != definition.version
                or r.unit != definition.unit or r.dependencies != definition.dependencies
                or r.status not in STATUSES or not isinstance(r.reason,str)):
            raise ValueError("Result differs from registered definition")
        value = r.value
        if value is not None and (type(value) not in (int,float)
                or (type(value) is float and not math.isfinite(value))):
            raise ValueError("Nonfinite or invalid indicator value")
        if (value is None) != (r.status in ("waiting","unavailable")):
            raise ValueError("Inconsistent indicator value and status")
        if type(value) is float and value == 0:
            value = 0.0
        through = _us(r.through_utc) if r.through_utc is not None else None
        if through is not None and through > instant:
            raise ValueError("Result data boundary is after evaluation")
        shares = snapshot.shares_reference
        if shares.observed_at_utc is not None and _us(shares.observed_at_utc) > instant:
            raise ValueError("Future shares reference")
        yield (seq,snapshot.symbol,target,value,r.status,through,r.reason,
               str(snapshot.tier),_json(_provenance(snapshot,target)))


def _summary(config,events,evaluations,points,event_digest,point_digest):
    result = {"events":events,"evaluations":evaluations,"points":points,
              "candidate_points":evaluations*len(VOLUME_TARGETS),
              "suppressed_points":evaluations*len(VOLUME_TARGETS)-points,
              "events_sha256":event_digest.hexdigest(),
              "points_sha256":point_digest.hexdigest()}
    result["generation_sha256"] = _hash((config,result))
    return result


def _open_read(path,*,allow_sealed=False):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON")
        if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
            raise ValueError("Not a supported candle indicator generation")
        meta = _metadata(db)
        if meta.get("state") not in (("COMPLETE","SEALED") if allow_sealed else ("COMPLETE",)):
            raise ValueError("Candle indicator generation is not complete")
        _validate_config(meta["configuration"])
        return db,meta
    except BaseException:
        db.close()
        raise


class CandleSeriesWriter:
    """Exclusive offline writer for the four opt-in targets.

    Append all evaluated batches, including zero-change batches, to retain
    ordering and evaluation counts. Only changed target records enter points.
    The caller owns canonical source replay, source selection and input
    scheduling; append does not certify the raw journal's completeness.
    """
    def __init__(self,path,*,config,commit_events=128):
        if type(commit_events) is not int or commit_events < 1:
            raise ValueError("Positive transaction bound required")
        self.path = Path(path).resolve()
        self.config = json.loads(_json(config))
        _validate_config(self.config)
        self.day = date.fromisoformat(self.config["session_date"])
        self.selected = set(self.config["symbols"])
        self.commit_events = commit_events
        self.db = None
        self.failed = False
        self.last_time = None
        self.latest = {}
        self.event_count = self.evaluation_count = self.point_count = 0
        self.event_digest = hashlib.sha256()
        self.point_digest = hashlib.sha256()
        with self.path.open("xb"):
            pass
        try:
            self.db = sqlite3.connect(self.path)
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.db.executescript(SCHEMA)
            _put(self.db,"configuration",self.config)
            _put(self.db,"state","BUILDING")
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

    def _require_open(self):
        if self.db is None or self.failed:
            raise ValueError("Candle generation writer is closed or failed")

    def append(self,*,event_id,kind,at,source_hash,snapshots):
        self._require_open()
        try:
            instant = _us(at)
            if (kind not in KINDS or not isinstance(event_id,str) or not event_id
                    or not isinstance(source_hash,str) or not source_hash
                    or at.astimezone(ET).date() != self.day
                    or (self.last_time is not None and instant < self.last_time)):
                raise ValueError("Invalid or out-of-order publication event")
            snapshots = sorted(snapshots,key=lambda s:s.symbol)
            symbols = [s.symbol for s in snapshots]
            if len(set(symbols)) != len(symbols):
                raise ValueError("Duplicate symbol evaluation")
            seq = self.event_count+1
            rows = []
            for snapshot in snapshots:
                for row in _candidate_rows(snapshot,seq,instant,self.day,self.selected):
                    key = row[1:3]
                    signature = _change_key(row)
                    if self.latest.get(key) != signature:
                        rows.append(row)
                        self.latest[key] = signature
            event = (seq,event_id,kind,instant,source_hash,_json(symbols),len(rows))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",event)
            self.db.executemany("INSERT INTO points VALUES(?,?,?,?,?,?,?,?,?)",rows)
            _feed(self.event_digest,event)
            for row in rows:
                _feed(self.point_digest,row)
            self.last_time = instant
            self.event_count = seq
            self.evaluation_count += len(symbols)
            self.point_count += len(rows)
            if seq % self.commit_events == 0:
                self.db.commit()
            return len(rows)
        except BaseException:
            self.failed = True
            self.db.rollback()
            raise

    def finish(self):
        self._require_open()
        if not self.point_count:
            raise ValueError("Cannot complete an empty candle generation")
        try:
            expected = _summary(self.config,self.event_count,self.evaluation_count,
                                self.point_count,self.event_digest,self.point_digest)
            _put(self.db,"summary",expected)
            _put(self.db,"state","SEALED")
            self.db.commit()
            self.close()
            if verify_candle_generation(self.path,allow_sealed=True) != expected:
                raise ValueError("Reopened candle generation differs from expected output")
            with closing(sqlite3.connect(self.path)) as db:
                with db:
                    if _metadata(db).get("state") != "SEALED":
                        raise ValueError("Candle generation seal changed")
                    _put(db,"state","COMPLETE")
            return expected
        except BaseException:
            self.failed = True
            self.close()
            raise


def verify_candle_generation(path,*,allow_sealed=False):
    """Verify ordered logical rows, change-only invariants and saved digests."""
    db,meta = _open_read(path,allow_sealed=allow_sealed)
    with closing(db):
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Broken candle generation foreign key")
        config = meta["configuration"]
        day = date.fromisoformat(config["session_date"])
        selected = set(config["symbols"])
        event_digest,point_digest = hashlib.sha256(),hashlib.sha256()
        latest = {}
        events = evaluations = points = 0
        last_time = None
        for event in db.execute("SELECT * FROM events ORDER BY event_no"):
            seq,event_id,kind,instant,source_hash,encoded,count = event
            symbols = json.loads(encoded)
            if (seq != events+1 or kind not in KINDS or not event_id or not source_hash
                    or _time(instant).astimezone(ET).date() != day
                    or (last_time is not None and instant < last_time)
                    or symbols != sorted(set(symbols)) or not set(symbols) <= selected):
                raise ValueError("Invalid candle publication event ledger")
            first = {(s,t) for s in symbols for t in VOLUME_TARGETS if (s,t) not in latest}
            actual = 0
            for row in db.execute("SELECT * FROM points WHERE event_no=? ORDER BY symbol,definition_id",(seq,)):
                key = row[1:3]
                if (row[1] not in symbols or row[2] not in VOLUME_TARGETS
                        or (row[5] is not None and row[5] > instant)):
                    raise ValueError("Unexpected stored candle point")
                signature = _change_key(row)
                if latest.get(key) == signature:
                    raise ValueError("Redundant candle publication")
                latest[key] = signature
                first.discard(key)
                actual += 1
                _feed(point_digest,row)
            if actual != count or first:
                raise ValueError("Missing initial or counted candle publications")
            _feed(event_digest,event)
            events += 1
            evaluations += len(symbols)
            points += actual
            last_time = instant
        observed = _summary(config,events,evaluations,points,event_digest,point_digest)
        if observed != meta["summary"]:
            raise ValueError("Candle generation manifest mismatch")
        return observed


@dataclass(frozen=True,slots=True)
class CandleSeriesPoint:
    symbol: str
    event_no: int
    event_id: str
    evaluated_at_utc: datetime
    tier: str
    result: IndicatorResult
    provenance: dict


class CandleSeriesReader:
    """Read-only changed values; as_of supplies the predecessor for a plot."""
    def __init__(self,path):
        self.path = Path(path).resolve()
        db,self.metadata = _open_read(self.path)
        db.close()

    def _read(self,symbol,target,*,start=None,end=None,latest=False):
        definition = INDICATOR_DEFINITIONS.get(target)
        if target not in VOLUME_TARGETS or definition is None:
            return
        db,_ = _open_read(self.path)
        with closing(db):
            where = "p.symbol=? AND p.definition_id=?"
            args = [symbol,target]
            if start is not None:
                where += " AND e.evaluated_us>=?"
                args.append(_us(start))
            if end is not None:
                where += " AND e.evaluated_us<=?"
                args.append(_us(end))
            order = " DESC LIMIT 1" if latest else ""
            for seq,eid,at,value,status,through,reason,tier,encoded in db.execute(
                    "SELECT p.event_no,e.event_id,e.evaluated_us,p.value,p.status,p.through_us,"
                    "p.reason,p.tier,p.provenance FROM points p JOIN events e USING(event_no) WHERE "
                    +where+" ORDER BY p.event_no"+order,args):
                yield CandleSeriesPoint(symbol,seq,eid,_time(at),tier,
                    IndicatorResult(target,definition.version,value,definition.unit,status,reason,
                                    _time(through),definition.dependencies),json.loads(encoded))

    def iter_series(self,symbol,target,*,start=None,end=None):
        return self._read(symbol,target,start=start,end=end)

    def as_of(self,symbol,target,at):
        """Latest published point at or before at; no inferred current freshness."""
        with closing(self._read(symbol,target,end=at,latest=True)) as points:
            return next(points,None)
