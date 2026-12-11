"""Separate, immutable-on-completion SQLite indicator series generations.

First implementation is deliberately a finished-session, fixed-reference
replay store. It has one write owner, bounded transactions and no API access.
It never opens a quote journal or historical reference catalog for writing.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from time import perf_counter

from .indicator_core import INDICATOR_DEFINITIONS, IndicatorResult
from .incremental_quote_engine import INITIAL_TARGETS, RAW_TARGET, NORMALIZED_TARGET
from .observation_overlay import ET, MembershipBand
from .quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent, _event_sort_key
from .quote_volume_indicators import ROLLING_SECONDS_OPTIONS

SCHEMA_VERSION = 1
APPLICATION_ID = 0x4d424953  # MBIS, distinct from source journals
REFERENCE_POLICY = "retrospective_saved_history_not_original_live_availability"
UTC = timezone.utc
EPOCH = datetime(1970,1,1,tzinfo=UTC)
STATUSES = ("ready","partial","waiting","unavailable")
TIERS = tuple(b.value for b in MembershipBand)

SCHEMA = """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE events (
    event_no INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE,
    evaluated_us INTEGER NOT NULL, kind TEXT NOT NULL, source_hash TEXT NOT NULL
);
CREATE INDEX events_time ON events(evaluated_us,event_no);
CREATE TABLE history_reference (
    symbol TEXT PRIMARY KEY, payload TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE reasons (reason_id INTEGER PRIMARY KEY, reason TEXT NOT NULL UNIQUE);
CREATE TABLE series (
    series_id INTEGER PRIMARY KEY, symbol TEXT NOT NULL,
    definition_id TEXT NOT NULL, definition_version INTEGER NOT NULL,
    unit TEXT NOT NULL, parameters TEXT NOT NULL, dependencies TEXT NOT NULL,
    point_count INTEGER NOT NULL DEFAULT 0, points_sha256 TEXT,
    UNIQUE(symbol,definition_id)
);
CREATE TABLE points (
    series_id INTEGER NOT NULL REFERENCES series(series_id),
    event_no INTEGER NOT NULL REFERENCES events(event_no),
    value CHECK(value IS NULL OR typeof(value) IN ('integer','real')),
    status TEXT NOT NULL CHECK(status IN ('ready','partial','waiting','unavailable')),
    through_us INTEGER,
    reason_id INTEGER NOT NULL REFERENCES reasons(reason_id),
    tier TEXT NOT NULL CHECK(tier IN ('outside_uni','uni','focus','hot')),
    PRIMARY KEY(series_id,event_no)
) WITHOUT ROWID;
"""


def _json(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)


def _feed(digest,row):
    digest.update(_json(row).encode("utf-8")+b"\n")


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _us(value):
    if not isinstance(value,datetime) or value.utcoffset() is None:
        raise ValueError("Timezone-aware indicator timestamp required")
    delta=value.astimezone(UTC)-EPOCH
    return (delta.days*86400+delta.seconds)*1000000+delta.microseconds


def _time(value):
    return EPOCH+timedelta(microseconds=value) if value is not None else None


def _reference_payload(reference):
    if reference is None:
        return _json(None)
    return _json({
        "status":reference.status,"reason":reference.reason,
        "point":reference.point.to_dict() if reference.point is not None else None,
        "prepared_at_utc":_time(_us(reference.prepared_at_utc)).isoformat()
            if reference.prepared_at_utc is not None else None,
        "source_fingerprint":reference.source_fingerprint,"request_key":reference.request_key,
    })


def _parameters(target,rolling_seconds):
    result={}
    if target in (RAW_TARGET,NORMALIZED_TARGET):
        result["rolling_seconds"]=rolling_seconds
    if target==NORMALIZED_TARGET:
        result.update(lookback_sessions=30,reference_policy=REFERENCE_POLICY)
    return result


def configuration(*,session_date,session_open,session_close,rolling_seconds,
                  active_targets=INITIAL_TARGETS,source_identity,implementation_identity,symbols=None):
    targets=tuple(active_targets)
    if (not targets or len(set(targets))!=len(targets)
            or any(t not in INITIAL_TARGETS for t in targets)):
        raise ValueError("Select supported distinct incremental indicator targets")
    if type(rolling_seconds) is not int or rolling_seconds not in ROLLING_SECONDS_OPTIONS:
        raise ValueError("Invalid rolling window")
    if (not isinstance(session_date,date) or isinstance(session_date,datetime)
            or _us(session_open)>=_us(session_close)
            or session_open.astimezone(ET).date()!=session_date
            or session_close.astimezone(ET).date()!=session_date):
        raise ValueError("Invalid session schedule")
    if not isinstance(source_identity,dict) or not source_identity or not implementation_identity:
        raise ValueError("Source and implementation identities are required")
    # Optional selected-symbol generation retains all source events but
    # materializes only the explicitly selected affected symbols.
    selection = {}
    if symbols is not None:
        selected = tuple(symbols)
        if (not selected or any(not isinstance(s,str) or not s or s!=s.strip().upper()
                                for s in selected) or len(set(selected))!=len(selected)):
            raise ValueError("Select distinct canonical symbols")
        selection["symbols"] = sorted(selected)
    # Freeze via JSON normalization, including target ordering and parameters.
    return json.loads(_json({**selection,
        "contract":"indicator-series-generation-v1","session_date":str(session_date),
        "opening_us":_us(session_open),"closing_us":_us(session_close),
        "reference_policy":REFERENCE_POLICY,"rolling_seconds":rolling_seconds,
        "source_identity":source_identity,"implementation_identity":implementation_identity,
        "targets":[{"definition_id":t,"version":INDICATOR_DEFINITIONS[t].version,
                    "unit":INDICATOR_DEFINITIONS[t].unit,
                    "dependencies":list(INDICATOR_DEFINITIONS[t].dependencies),
                    "parameters":_parameters(t,rolling_seconds)} for t in targets],
    }))


def _metadata(connection):
    return {key:json.loads(value) for key,value in connection.execute("SELECT key,value FROM metadata")}


def _put(connection,key,value):
    connection.execute("INSERT INTO metadata(key,value) VALUES(?,?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,_json(value)))


def _connect_read(path,*,allow_sealed=False):
    connection=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        if (connection.execute("PRAGMA application_id").fetchone()[0]!=APPLICATION_ID
                or connection.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA_VERSION):
            raise ValueError("Not a supported indicator series database")
        meta=_metadata(connection)
        if meta.get("state") not in (("SEALED","COMPLETE") if allow_sealed else ("COMPLETE",)):
            raise ValueError("Indicator generation is incomplete")
        return connection,meta
    except BaseException:
        connection.close()
        raise


@dataclass(frozen=True,slots=True)
class StoredIndicatorPoint:
    symbol: str
    event_no: int
    event_id: str
    evaluated_at_utc: datetime
    tier: str
    result: IndicatorResult


class IndicatorSeriesWriter:
    """New-file-only writer; failed or interrupted builds are never resumed in place.

    Rebuild into a new file from the same inputs. Logical generation hashes
    exclude the output filename, elapsed time, and SQLite physical layout.
    """
    def __init__(self,path,*,config,commit_points=20000):
        if type(commit_points) is not int or commit_points<1:
            raise ValueError("Positive transaction bound required")
        self.path=Path(path).resolve()
        self.config=json.loads(_json(config))
        if self.config.get("contract")!="indicator-series-generation-v1":
            raise ValueError("Invalid generation configuration")
        self.day=date.fromisoformat(self.config["session_date"])
        self.targets={t["definition_id"]:t for t in self.config["targets"]}
        validated=configuration(
            session_date=self.day,session_open=_time(self.config["opening_us"]),
            session_close=_time(self.config["closing_us"]),rolling_seconds=self.config["rolling_seconds"],
            active_targets=tuple(self.targets),source_identity=self.config["source_identity"],
            implementation_identity=self.config["implementation_identity"],
            symbols=self.config.get("symbols"),
        )
        if validated!=self.config:
            raise ValueError("Invalid target or reference configuration")
        self.selected=set(self.config["symbols"]) if "symbols" in self.config else None
        self.commit_points=commit_points
        self.connection=None
        self.failed=False
        self.last_key=None
        self.tiers={}
        self.tracked=set()
        self.revision=-1
        self.event_count=self.point_count=self.evaluation_count=0
        self.pending_points=self.pending_events=0
        self.event_digest=hashlib.sha256()
        self.references={}
        self.series={}
        self.reasons={}
        self.commit_count=0
        self.commit_seconds=0.0
        # The caller creates an isolated output directory. Exclusive creation
        # protects any existing database (including an accidentally supplied source).
        with self.path.open("xb"):
            pass
        try:
            self.connection=sqlite3.connect(self.path)
            self.connection.execute("PRAGMA foreign_keys=ON")
            self.connection.execute("PRAGMA journal_mode=DELETE")
            self.connection.execute("PRAGMA synchronous=FULL")
            self.connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.connection.executescript(SCHEMA)
            _put(self.connection,"configuration",self.config)
            _put(self.connection,"state","BUILDING")
            self.connection.commit()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

    def close(self):
        if self.connection is not None:
            self.connection.close()  # uncommitted work rolls back
            self.connection=None

    def _require_open(self):
        if self.connection is None or self.failed:
            raise ValueError("Generation writer is closed or failed")

    def _series(self,symbol,target):
        key=(symbol,target)
        existing=self.series.get(key)
        if existing is not None:
            return existing
        t=self.targets[target]
        row=(symbol,target,t["version"],t["unit"],_json(t["parameters"]),_json(t["dependencies"]))
        cursor=self.connection.execute(
            "INSERT INTO series(symbol,definition_id,definition_version,unit,parameters,dependencies) "
            "VALUES(?,?,?,?,?,?)",row)
        existing=[cursor.lastrowid,row,0,hashlib.sha256()]
        self.series[key]=existing
        return existing

    def _reason(self,reason):
        if reason not in self.reasons:
            cursor=self.connection.execute("INSERT INTO reasons(reason) VALUES(?)",(reason,))
            self.reasons[reason]=cursor.lastrowid
        return self.reasons[reason]

    def _commit(self):
        tick=perf_counter()
        self.connection.commit()
        self.commit_seconds+=perf_counter()-tick
        self.commit_count+=1
        self.pending_points=self.pending_events=0

    def append(self,event,snapshots):
        """Append exactly one causal event and its affected-symbol evaluations."""
        self._require_open()
        try:
            self._append(event,tuple(snapshots))
        except BaseException:
            self.failed=True
            self.connection.rollback()
            raise

    def _append(self,event,snapshots):
        if not isinstance(event,(MembershipRevisionEvent,QuoteAcquisitionEvent)):
            raise ValueError("Schema-v2 event required")
        key=_event_sort_key(event)
        evaluated=_us(event.available_at_utc)
        if self.last_key is not None and key<=self.last_key:
            raise ValueError("Duplicate or out-of-order derived event")
        identity=event.revision if isinstance(event,MembershipRevisionEvent) else event.acquisition
        if identity.session_date!=self.day or event.available_at_utc.astimezone(ET).date()!=self.day:
            raise ValueError("Event session mismatch")
        symbols={s.symbol for s in snapshots}
        if len(symbols)!=len(snapshots):
            raise ValueError("Duplicate symbol evaluation")
        if isinstance(event,MembershipRevisionEvent):
            revision=event.revision
            if revision.revision!=self.revision+1:
                raise ValueError("Require contiguous membership revisions starting at r0")
            next_tiers=dict.fromkeys(revision.uni_symbols,MembershipBand.UNI.value)
            next_tiers.update(dict.fromkeys(revision.focus_symbols,MembershipBand.FOCUS.value))
            next_tiers.update(dict.fromkeys(revision.hot_symbols,MembershipBand.HOT.value))
            expected={s for s in self.tiers.keys()|next_tiers.keys()
                      if self.tiers.get(s)!=next_tiers.get(s)}
            if self.selected is not None:
                expected &= self.selected
            if symbols!=expected:
                raise ValueError("Membership event must retain every changed-symbol evaluation" if self.selected is None
                                 else "Membership event must retain every selected changed-symbol evaluation")
            self.tiers=next_tiers
            self.tracked.update(next_tiers)
            self.revision=revision.revision
        else:
            expected={r.symbol for r in event.observations}
            if (self.revision<0 or identity.channel_revision>self.revision
                    or not expected<=self.tracked):
                raise ValueError("Quote event membership is invalid")
            if self.selected is not None:
                expected &= self.selected
            if symbols!=expected:
                raise ValueError("Quote event must retain every affected-symbol evaluation" if self.selected is None
                                 else "Quote event must retain every selected affected-symbol evaluation")
        seq=self.event_count+1
        event_row=(seq,event.event_id,evaluated,event.kind.value,identity.content_sha256)
        self.connection.execute("INSERT INTO events VALUES(?,?,?,?,?)",event_row)
        _feed(self.event_digest,event_row)
        rows=[]
        for snapshot in snapshots:
            symbol=snapshot.symbol
            if (snapshot.session_date!=self.day or _us(snapshot.evaluated_at_utc)!=evaluated
                    or set(snapshot.results)!=set(self.targets)
                    or str(snapshot.tier)!=self.tiers.get(symbol,MembershipBand.OUTSIDE_UNI.value)):
                raise ValueError("Snapshot session, time, target or tier mismatch")
            if RAW_TARGET in self.targets or NORMALIZED_TARGET in self.targets:
                if (snapshot.rolling is None
                        or snapshot.rolling.requested_seconds!=self.config["rolling_seconds"]):
                    raise ValueError("Snapshot rolling-window parameter differs from generation")
            reference=snapshot.history_reference
            if symbol not in self.references:
                payload=_reference_payload(reference)
                self.references[symbol]=(reference,payload)
                self.connection.execute("INSERT INTO history_reference VALUES(?,?)",(symbol,payload))
            elif reference is not self.references[symbol][0] and _reference_payload(reference)!=self.references[symbol][1]:
                raise ValueError("Historical reference changed within a fixed-reference generation")
            for target,t in self.targets.items():
                r=snapshot.results[target]
                if (r.definition_id!=target or r.definition_version!=t["version"]
                        or r.unit!=t["unit"] or tuple(t["dependencies"])!=r.dependencies
                        or r.status not in STATUSES or not isinstance(r.reason,str)):
                    raise ValueError("Indicator result differs from configured definition")
                value=r.value
                if value is not None and (type(value) not in (int,float)
                        or (type(value) is float and not math.isfinite(value))):
                    raise ValueError("Indicator value must be a finite number or NULL")
                # SQLite stores signed zero as ordinary zero; our indicators do
                # not distinguish signed zero. Preserve integer/float otherwise.
                if type(value) is float and value==0:
                    value=0.0
                through=_us(r.through_utc) if r.through_utc is not None else None
                if through is not None and through>evaluated:
                    raise ValueError("Result data boundary is after its evaluation")
                series=self._series(symbol,target)
                tier=str(snapshot.tier)
                _feed(series[3],(seq,value,r.status,through,r.reason,tier))
                series[2]+=1
                rows.append((series[0],seq,value,r.status,through,self._reason(r.reason),tier))
        self.connection.executemany("INSERT INTO points VALUES(?,?,?,?,?,?,?)",rows)
        self.last_key=key
        self.event_count=seq
        self.evaluation_count+=len(snapshots)
        self.point_count+=len(rows)
        self.pending_points+=len(rows)
        self.pending_events+=1
        if self.pending_points>=self.commit_points or self.pending_events>=128:
            self._commit()

    def finish(self):
        """Seal expected logical digests, reopen read-only and verify every row."""
        self._require_open()
        if not self.event_count or not self.point_count:
            raise ValueError("Cannot complete an empty indicator generation")
        try:
            entries=[]
            for sid,row,count,digest in self.series.values():
                checksum=digest.hexdigest()
                self.connection.execute("UPDATE series SET point_count=?,points_sha256=? WHERE series_id=?",
                                        (count,checksum,sid))
                entries.append((*row,count,checksum))
            summary={
                "events":self.event_count,"evaluations":self.evaluation_count,
                "points":self.point_count,"series":len(entries),"symbols":len(self.references),
                "events_sha256":self.event_digest.hexdigest(),
                "references_sha256":_hash(sorted((s,p) for s,(_,p) in self.references.items())),
                "series_sha256":_hash(sorted(entries)),
            }
            summary["generation_sha256"]=_hash((self.config,summary))
            _put(self.connection,"summary",summary)
            _put(self.connection,"state","SEALED")
            self._commit()
            self.close()
            checked=verify_generation(self.path,allow_sealed=True)
            if checked!=summary:
                raise ValueError("Reopened indicator generation differs from expected output")
            # Only the exclusive builder changes the seal. The public reader
            # refuses BUILDING/SEALED outputs, including interrupted builds.
            with closing(sqlite3.connect(self.path)) as connection:
                with connection:
                    if _metadata(connection).get("state")!="SEALED":
                        raise ValueError("Generation seal changed unexpectedly")
                    _put(connection,"state","COMPLETE")
            return summary
        except BaseException:
            self.failed=True
            self.close()
            raise


def verify_generation(path,*,allow_sealed=False):
    """Read every logical record; reject lost, extra or changed points."""
    connection,meta=_connect_read(path,allow_sealed=allow_sealed)
    with closing(connection):
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Indicator database has a broken foreign key")
        expected=meta["summary"]
        config=meta["configuration"]
        targets={t["definition_id"]:t for t in config["targets"]}
        event_digest=hashlib.sha256()
        event_count=0
        for row in connection.execute("SELECT * FROM events ORDER BY event_no"):
            event_count+=1
            if row[0]!=event_count:
                raise ValueError("Indicator event sequence is not contiguous")
            _feed(event_digest,row)
        refs=connection.execute("SELECT symbol,payload FROM history_reference ORDER BY symbol").fetchall()
        selected=set(config["symbols"]) if "symbols" in config else None
        if selected is not None and not {s for s,_ in refs}<=selected:
            raise ValueError("Unexpected unselected historical reference")
        entries=[]
        point_count=0
        reasons=dict(connection.execute("SELECT reason_id,reason FROM reasons"))
        for sid,*row in connection.execute(
                "SELECT series_id,symbol,definition_id,definition_version,unit,parameters,dependencies,"
                "point_count,points_sha256 FROM series ORDER BY symbol,definition_id"):
            symbol,target,version,unit,parameters,deps,count,checksum=row
            t=targets.get(target)
            if ((selected is not None and symbol not in selected)
                    or t is None or (version,unit,parameters,deps)!=(t["version"],t["unit"],
                    _json(t["parameters"]),_json(t["dependencies"]))):
                raise ValueError("Saved series definition differs from generation configuration")
            digest=hashlib.sha256()
            actual=0
            for seq,value,status,through,reason_id,tier in connection.execute(
                    "SELECT event_no,value,status,through_us,reason_id,tier FROM points "
                    "WHERE series_id=? ORDER BY event_no",(sid,)):
                _feed(digest,(seq,value,status,through,reasons[reason_id],tier))
                actual+=1
            if actual!=count or digest.hexdigest()!=checksum:
                raise ValueError("Stored indicator series differs: "+symbol+" / "+target)
            entries.append(tuple(row))
            point_count+=actual
        if point_count%len(targets):
            raise ValueError("Incomplete indicator evaluation")
        summary={
            "events":event_count,"evaluations":point_count//len(targets),"points":point_count,
            "series":len(entries),"symbols":len(refs),"events_sha256":event_digest.hexdigest(),
            "references_sha256":_hash(refs),"series_sha256":_hash(entries),
        }
        summary["generation_sha256"]=_hash((config,summary))
        if summary!=expected:
            raise ValueError("Indicator generation manifest mismatch")
        return summary


class IndicatorSeriesReader:
    """Read complete generations without a connection to the raw journal."""
    def __init__(self,path):
        self.path=Path(path).resolve()
        connection,self.metadata=_connect_read(self.path)
        connection.close()

    def iter_series(self,symbol,definition_id,*,start=None,end=None):
        """Inclusive evaluation-time bounds; preserve the separate data boundary."""
        connection,meta=_connect_read(self.path)
        with closing(connection):
            definition=connection.execute(
                "SELECT series_id,definition_version,unit,dependencies FROM series "
                "WHERE symbol=? AND definition_id=?",(symbol,definition_id)).fetchone()
            if definition is None:
                return
            sid,version,unit,deps=definition
            args=[sid]
            where="p.series_id=?"
            if start is not None:
                where+=" AND p.event_no>=(SELECT min(event_no) FROM events WHERE evaluated_us>=?)"
                args.append(_us(start))
            if end is not None:
                where+=" AND p.event_no<=(SELECT max(event_no) FROM events WHERE evaluated_us<=?)"
                args.append(_us(end))
            for seq,event_id,evaluated,tier,value,status,through,reason in connection.execute(
                    "SELECT p.event_no,e.event_id,e.evaluated_us,p.tier,p.value,p.status,p.through_us,r.reason "
                    "FROM points p JOIN events e USING(event_no) JOIN reasons r USING(reason_id) WHERE "
                    +where+" ORDER BY p.event_no",args):
                yield StoredIndicatorPoint(symbol,seq,event_id,_time(evaluated),tier,
                    IndicatorResult(definition_id,version,value,unit,status,reason,_time(through),tuple(json.loads(deps))))
