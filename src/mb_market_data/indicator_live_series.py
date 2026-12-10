"""Transactional live indicator-series pilot, independent of the daily owner.

One local writer (OS lock in launcher), WAL readers, one atomic transaction
per bounded batch of source events. Recovery reconstructs the engine from
the raw committed prefix and the reference changes actually recorded here.
Never replay an interrupted prefix against today's replacement baseline.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3

from .history_stats import _baseline
from .incremental_quote_engine import INITIAL_TARGETS, IncrementalQuoteEngine, NORMALIZED_TARGET
from .indicator_core import IndicatorResult, INDICATOR_DEFINITIONS
from .indicator_live_source import event_identity
from .indicator_series_store import (
    _json, _hash, _us, _time, _metadata, _put, configuration, StoredIndicatorPoint,
)

UTC=timezone.utc
APPLICATION_ID=0x4d42494c  # MBIL; never open an offline completed generation as live
SCHEMA_VERSION=1
REFERENCE_POLICY="observed_live_reference_on_next_eligible_symbol_event_v1"
SCHEMA="""
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE events(
    event_no INTEGER PRIMARY KEY,event_id TEXT NOT NULL UNIQUE,evaluated_us INTEGER NOT NULL,
    source_hash TEXT NOT NULL,observed_us INTEGER NOT NULL,reference_updates TEXT NOT NULL,
    point_count INTEGER NOT NULL,points_sha256 TEXT NOT NULL
);
CREATE INDEX events_time ON events(evaluated_us,event_no);
CREATE TABLE series(
    series_id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,definition_id TEXT NOT NULL,
    UNIQUE(symbol,definition_id)
);
CREATE TABLE reasons(reason_id INTEGER PRIMARY KEY,reason TEXT NOT NULL UNIQUE);
CREATE TABLE points(
    series_id INTEGER NOT NULL REFERENCES series(series_id),
    event_no INTEGER NOT NULL REFERENCES events(event_no),
    value CHECK(value IS NULL OR typeof(value) IN ('integer','real')),
    status TEXT NOT NULL CHECK(status IN ('ready','partial','waiting','unavailable')),
    through_us INTEGER,reason_id INTEGER NOT NULL REFERENCES reasons(reason_id),
    tier TEXT NOT NULL CHECK(tier IN ('outside_uni','uni','focus','hot')),
    PRIMARY KEY(series_id,event_no)
) WITHOUT ROWID;
CREATE INDEX points_event ON points(event_no,series_id);
"""


def live_configuration(**kwargs):
    cfg=configuration(**kwargs)
    cfg["contract"]="live-indicator-series-v1"
    cfg["reference_policy"]=REFERENCE_POLICY
    for target in cfg["targets"]:
        if target["definition_id"]==NORMALIZED_TARGET:
            target["parameters"]["reference_policy"]=REFERENCE_POLICY
    return cfg


def _check_identity(db):
    if (db.execute("PRAGMA application_id").fetchone()[0]!=APPLICATION_ID
            or db.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA_VERSION):
        raise ValueError("Not a supported live indicator database")
    return _metadata(db)


def open_reader(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        _check_identity(db)
        return db
    except BaseException:
        db.close()
        raise


def reference_update(symbol,baseline,error,observed_at):
    """Retain actual catalog-observation time and validated dated reference."""
    return {"symbol":symbol,"baseline":baseline.to_dict() if baseline is not None else None,
            "error":error,"observed_us":_us(observed_at)}


def apply_updates(engine,updates,affected,instant):
    seen=set()
    for update in updates:
        symbol=update["symbol"]
        if symbol in seen or symbol not in affected or update["observed_us"]>_us(instant):
            raise ValueError("Reference update is not causal for the affected symbol")
        seen.add(symbol)
        baseline=_baseline(update["baseline"]) if update["baseline"] is not None else None
        if baseline is not None and _us(baseline.prepared_at_utc)>_us(instant):
            raise ValueError("Reference was prepared after the evaluation boundary")
        engine.update_history_reference(symbol,baseline,at=instant,error=update["error"])


def logical_rows(snapshots,*,targets,instant):
    rows=[]
    for s in snapshots:
        if s.evaluated_at_utc!=instant or set(s.results)!=set(targets):
            raise ValueError("Unexpected indicator evaluation boundary or targets")
        for target in targets:
            r=s.results[target]
            definition=INDICATOR_DEFINITIONS[target]
            if (r.definition_id!=target or r.definition_version!=definition.version
                    or r.unit!=definition.unit or r.dependencies!=definition.dependencies
                    or r.status not in ("ready","partial","waiting","unavailable")):
                raise ValueError("Indicator result differs from definition")
            value=r.value
            if value is not None and (type(value) not in (int,float)
                    or (type(value) is float and not math.isfinite(value))):
                raise ValueError("Non-finite indicator value")
            if type(value) is float and value==0:
                value=0.0
            through=_us(r.through_utc) if r.through_utc is not None else None
            if through is not None and through>_us(instant):
                raise ValueError("Result data boundary after evaluation")
            rows.append((s.symbol,target,value,r.status,through,r.reason,str(s.tier)))
    rows.sort(key=lambda r:(r[0],r[1]))
    return rows


class LiveIndicatorSeries:
    """Single-owner live materialization. In-memory state is rebuilt on resume."""
    def __init__(self,path,*,config,resume=False):
        self.path=Path(path).resolve()
        self.config=json.loads(_json(config))
        if self.config.get("contract")!="live-indicator-series-v1":
            raise ValueError("Invalid live configuration")
        from datetime import date
        self.engine=IncrementalQuoteEngine(
            session_date=date.fromisoformat(self.config["session_date"]),
            session_open=_time(self.config["opening_us"]),session_close=_time(self.config["closing_us"]),
            rolling_seconds=self.config["rolling_seconds"],
            active_targets=tuple(t["definition_id"] for t in self.config["targets"]),live_mode=True,
        )
        validated=live_configuration(
            session_date=self.engine.session_date,session_open=self.engine.opening,session_close=self.engine.closing,
            rolling_seconds=self.engine.rolling_seconds,active_targets=self.engine.active_targets,
            source_identity=self.config["source_identity"],
            implementation_identity=self.config["implementation_identity"],
        )
        if self.config!=validated:
            raise ValueError("Live configuration differs from registered definitions")
        self.db=None
        self.prefix=[]
        self.reference_payloads={}
        self.failed=False
        self.point_count=0
        if not resume:
            with self.path.open("xb"):
                pass
        elif not self.path.is_file():
            raise FileNotFoundError("No prior live database to resume")
        try:
            self.db=sqlite3.connect(self.path,timeout=2)
            if resume:
                meta=_check_identity(self.db)
                if meta["configuration"]!=self.config:
                    raise ValueError("Live source/configuration/implementation differs; do not overwrite")
            else:
                self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                self.db.executescript(SCHEMA)
                _put(self.db,"configuration",self.config)
                self.db.commit()
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower()!="wal":
                raise ValueError("Live database requires WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.durable_prefix=[tuple(row) for row in self.db.execute(
                "SELECT event_id,evaluated_us,source_hash FROM events ORDER BY event_no")]
            self.series=dict(((s,t),sid) for sid,s,t in self.db.execute(
                "SELECT series_id,symbol,definition_id FROM series"))
            self.reasons=dict((r,i) for i,r in self.db.execute("SELECT reason_id,reason FROM reasons"))
            if self.db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Broken live database foreign key")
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
            self.db=None

    @property
    def recovered(self):
        return len(self.prefix)>=len(self.durable_prefix)

    def _ensure(self):
        if self.db is None or self.failed:
            raise ValueError("Live series owner is closed or failed; recover from disk")

    def _rows(self,event,updates):
        affected=self.engine.apply(event)
        apply_updates(self.engine,updates,affected,event.available_at_utc)
        for item in updates:
            self.reference_payloads[item["symbol"]]=_json((item["baseline"],item["error"]))
        snapshots=tuple(self.engine.evaluate(s) for s in affected)
        return logical_rows(snapshots,targets=self.engine.active_targets,instant=event.available_at_utc)

    def recover_event(self,event):
        """Replay the exact saved update schedule and compare every stored row."""
        self._ensure()
        seq=len(self.prefix)+1
        try:
            if self.recovered or event_identity(event)!=self.durable_prefix[seq-1]:
                raise ValueError("Recovery source differs from durable prefix")
            saved=self.db.execute(
                "SELECT reference_updates,point_count,points_sha256,observed_us FROM events WHERE event_no=?",
                (seq,)).fetchone()
            if saved is None or saved[3]<_us(event.available_at_utc):
                raise ValueError("Missing or noncausal saved event")
            updates=json.loads(saved[0])
            expected=self._rows(event,updates)
            actual=self.db.execute(
                "SELECT s.symbol,s.definition_id,p.value,p.status,p.through_us,r.reason,p.tier "
                "FROM points p JOIN series s USING(series_id) JOIN reasons r USING(reason_id) "
                "WHERE p.event_no=? ORDER BY s.symbol,s.definition_id",(seq,)).fetchall()
            checksum=_hash((updates,expected))
            if (len(expected)!=saved[1] or checksum!=saved[2] or _json(actual)!=_json(expected)):
                raise ValueError("Recovered indicator results differ from committed rows")
            self.prefix.append(event_identity(event))
            self.point_count+=len(expected)
        except BaseException:
            self.failed=True
            raise

    def _series_id(self,symbol,target):
        key=(symbol,target)
        if key not in self.series:
            self.series[key]=self.db.execute("INSERT INTO series(symbol,definition_id) VALUES(?,?)",key).lastrowid
        return self.series[key]

    def _reason_id(self,reason):
        if reason not in self.reasons:
            self.reasons[reason]=self.db.execute("INSERT INTO reasons(reason) VALUES(?)",(reason,)).lastrowid
        return self.reasons[reason]

    def append_batch(self,events,*,observed_at,choose_updates):
        """Commit new events, reference changes and results atomically.

        On any failure the in-memory engine is discarded; a new owner must
        recover the durable prefix. Readers see only the committed prefix.
        """
        self._ensure()
        if not self.recovered:
            raise ValueError("Recover complete prior prefix before appending")
        events=tuple(events)
        if not events:
            return 0
        if len(events)>64:
            raise ValueError("Bounded event batch required")
        added=[]
        count=0
        try:
            with self.db:
                for event in events:
                    identity=event_identity(event)
                    if _us(observed_at)<identity[1]:
                        raise ValueError("Cannot publish a future event")
                    # Apply before choosing updates, so changed-symbol membership
                    # is known. Reference updates are effective only at this event.
                    affected=self.engine.apply(event)
                    updates=tuple(choose_updates(event,affected))
                    apply_updates(self.engine,updates,affected,event.available_at_utc)
                    for item in updates:
                        self.reference_payloads[item["symbol"]]=_json((item["baseline"],item["error"]))
                    rows=logical_rows((self.engine.evaluate(s) for s in affected),
                        targets=self.engine.active_targets,instant=event.available_at_utc)
                    seq=len(self.prefix)+len(added)+1
                    self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                        (seq,*identity,_us(observed_at),_json(updates),len(rows),_hash((updates,rows))))
                    self.db.executemany("INSERT INTO points VALUES(?,?,?,?,?,?,?)",(
                        (self._series_id(s,t),seq,v,status,through,self._reason_id(reason),tier)
                        for s,t,v,status,through,reason,tier in rows))
                    added.append(identity)
                    count+=len(rows)
            # Only expose the new watermark after the whole transaction commits.
            self.prefix.extend(added)
            self.point_count+=count
            return count
        except BaseException:
            self.failed=True
            raise


class LiveIndicatorReader:
    """Read committed time series; last value is not a current freshness verdict."""
    def __init__(self,path):
        self.path=Path(path).resolve()
        with closing(open_reader(self.path)) as db:
            self.config=_metadata(db)["configuration"]
        self.targets={t["definition_id"]:t for t in self.config["targets"]}

    def summary(self):
        with closing(open_reader(self.path)) as db:
            db.execute("BEGIN")
            n,points,latest=db.execute(
                "SELECT count(*),coalesce(sum(point_count),0),max(evaluated_us) FROM events").fetchone()
            return {"events":n,"points":points,"through_utc":_time(latest).isoformat() if latest is not None else None}

    def iter_series(self,symbol,target,*,start=None,end=None):
        t=self.targets.get(target)
        if t is None:
            return
        with closing(open_reader(self.path)) as db:
            where="s.symbol=? AND s.definition_id=?"
            args=[symbol,target]
            if start is not None:
                where+=" AND p.event_no>=(SELECT min(event_no) FROM events WHERE evaluated_us>=?)"
                args.append(_us(start))
            if end is not None:
                where+=" AND p.event_no<=(SELECT max(event_no) FROM events WHERE evaluated_us<=?)"
                args.append(_us(end))
            for seq,eid,at,tier,value,status,through,reason in db.execute(
                "SELECT p.event_no,e.event_id,e.evaluated_us,p.tier,p.value,p.status,p.through_us,r.reason "
                "FROM points p JOIN series s USING(series_id) JOIN events e USING(event_no) "
                "JOIN reasons r USING(reason_id) WHERE "+where+" ORDER BY p.event_no",args):
                yield StoredIndicatorPoint(symbol,seq,eid,_time(at),tier,
                    IndicatorResult(target,t["version"],value,t["unit"],status,reason,
                                    _time(through),tuple(t["dependencies"])))
