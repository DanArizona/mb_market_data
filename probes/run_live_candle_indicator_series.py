"""Independent continuous live candle-indicator pilot (#2–5).

Read the exact dated daily journal, retained live OHLCV bundles and prepared
history locally. No provider, collector control or OHLCV selection writes.
Explicit --live is required; each run owns a new isolated derived file.
Ctrl+C stops only this foreground process. Recovery is not yet supported.
"""
from __future__ import annotations

import argparse
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from time import perf_counter,sleep

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"probes")]

from mb_market_data.acquisition_health import atomic_json,operation_lock
from mb_market_data.history_stats import PreparedBaseline
from mb_market_data.indicator_history_reference import baseline_matches
from mb_market_data.indicator_live_candle_series import (
    LiveCandleSeries,LiveCandleSeriesReader,CandleBoundary,CandleInputObservation,
    live_candle_configuration,
)
from mb_market_data.indicator_live_source import CommittedIndicatorSource
from mb_market_data.indicator_series_store import _hash,_us
from mb_market_data.incremental_quote_engine import VOLUME_TARGETS
from mb_market_data.observation_overlay import ET,OHLCV_INTERVAL,sha256_file
from mb_market_data.overlay_live_ohlcv import LiveOHLCVReader,_symbol
from run_live_indicator_series import load_plan,live_identity

UTC=timezone.utc
DELAY_SECONDS=10
REFRESH_SECONDS=2
HISTORY_SECONDS=15
BATCH_EVENTS=16
MAX_PENDING=128
MAX_SYMBOLS=3
CLOSE_INPUT_GRACE_SECONDS=60
CLOSE_GRACE_SECONDS=120


def now():
    return datetime.now(UTC)


def _publication_key(item):
    if isinstance(item,CandleInputObservation):
        return _us(item.observed_at),1
    if isinstance(item,CandleBoundary):
        return _us(item.at),2
    return _us(item.available_at_utc),0


def publish_eligible(series,batch,pending,*,cutoff,clock=now):
    """Merge only the safe prefix of three event streams.

    If the journal batch is truncated, local inputs/boundaries at its final
    timestamp must wait for the next read: more journal events can share
    that instant. Only a completely drained eligible prefix authorizes
    local publications at the inclusive cutoff. Writer and source guards
    reject a subsequently discovered late event behind the merged frontier.
    """
    events=list(batch.events)
    reached=len(series.prefix)+len(events)
    if (not 0<=reached<=batch.eligible_events<=batch.committed_events
            or (not events and reached<batch.eligible_events)
            or any(e.available_at_utc>cutoff for e in events)
            or any(a.available_at_utc>b.available_at_utc for a,b in zip(events,events[1:]))):
        raise ValueError("Inconsistent bounded journal batch")
    caught_up=reached==batch.eligible_events
    horizon=cutoff if caught_up else events[-1].available_at_utc
    stamp=_us(horizon)
    def eligible(t):
        return t<=stamp if caught_up else t<stamp

    local=[i for i in pending if eligible(_us(i.observed_at))]
    boundary=series.next_boundary
    while boundary<=series.engine.closing and eligible(_us(boundary)):
        events.append(CandleBoundary(boundary))
        boundary+=OHLCV_INTERVAL
    events.extend(local)
    # Stable sorting preserves the source's canonical order for equal-time
    # journal events. Local observations precede the clock at equal times.
    events.sort(key=_publication_key)
    series.engine.register_poll_cadence(batch.poll_seconds_by_run)
    for i in range(0,len(events),BATCH_EVENTS):
        series.append_batch(events[i:i+BATCH_EVENTS],observed_at=clock())
    pending[:]=[i for i in pending if not eligible(_us(i.observed_at))]
    return caught_up


class LocalInputRefresh:
    """Small fixed selection, local-only reads, changed observations queued.

    A change becomes eligible at the actual read-completion timestamp, not
    the receipt/preparation timestamp inside the payload. Keep each observed
    change until published, even if a later observation reverses it.
    """
    def __init__(self,candles,lookup,*,clock=now):
        self.candles=candles
        self.lookup=lookup
        self.clock=clock
        self.pending=[]
        self.seen={}
        self.last_candle_read=None
        self.last_history_read=None
        self.history_index=0
        self.candle_reads=self.history_reads=self.errors=0

    def _record(self,item):
        payload=item.payload()
        payload.pop("observed_us")
        identity=_hash(payload)
        key=(item.symbol,item.kind)
        if self.seen.get(key)==identity:
            return
        if len(self.pending)>=MAX_PENDING:
            raise ValueError("Local input publication backlog exceeded")
        self.seen[key]=identity
        self.pending.append(item)

    def refresh(self,series):
        active=sorted(series.selected & set(series.engine.active_symbols))
        if not active:
            return
        at=self.clock()
        if (self.last_candle_read is None
                or at-self.last_candle_read>=timedelta(seconds=REFRESH_SECONDS)):
            for symbol in active:
                cache=error=None
                try:
                    cache=self.candles.latest(symbol,now=self.clock())
                except (OSError,ValueError,TypeError,KeyError,sqlite3.DatabaseError) as exc:
                    error=f"{type(exc).__name__}: {exc}"
                    self.errors+=1
                self.candle_reads+=1
                self._record(CandleInputObservation(symbol,"candle",self.clock(),
                                                    cache=cache,error=error))
            self.last_candle_read=self.clock()
        at=self.clock()
        if (self.last_history_read is None
                or at-self.last_history_read>=timedelta(seconds=HISTORY_SECONDS)):
            symbol=active[self.history_index%len(active)]
            self.history_index+=1
            baseline=error=None
            try:
                baseline=self.lookup(symbol,series.day)
                observed=self.clock()
                if baseline is not None and (
                        not isinstance(baseline,PreparedBaseline)
                        or not baseline_matches(baseline,symbol=symbol,session_date=series.day,
                            bounds=(series.engine.opening,series.engine.closing))
                        or baseline.prepared_at_utc>observed):
                    raise ValueError("Incompatible or not-yet-visible dated history reference")
            except (OSError,ValueError,TypeError,KeyError,sqlite3.DatabaseError) as exc:
                baseline=None
                error=f"{type(exc).__name__}: {exc}"
                self.errors+=1
            self.history_reads+=1
            observed=self.clock()
            self._record(CandleInputObservation(symbol,"history",observed,
                                                baseline=baseline,error=error))
            self.last_history_read=observed


def pilot(series,source,refresh,*,plan_path,plan_hash,status_path,clock=now,wait=sleep):
    reader=LiveCandleSeriesReader(series.path)
    eligible=committed=busy=0
    last_report=None
    previous_at=None
    last_batch_seconds=0.0

    def publish(phase,detail=None):
        # After an aborted transaction, RAM may be ahead of disk. Report
        # the durable derived prefix, not the poisoned in-memory counters.
        saved=reader.summary()
        observed=clock()
        payload={"phase":phase,"pid":os.getpid(),"observed_at_utc":observed.isoformat(),
                 "database":str(series.path),"selected_symbols":sorted(series.selected),
                 "source_eligible_events":eligible,"source_committed_events":committed,
                 "source_backlog":max(0,eligible-saved["journal_events"]),
                 "pending_local_inputs":len(refresh.pending),
                 "candle_reads":refresh.candle_reads,"history_reads":refresh.history_reads,
                 "input_read_errors":refresh.errors,"source_busy_retries":busy,
                 "processing_delay_seconds":DELAY_SECONDS,
                 "latest_batch_seconds":round(last_batch_seconds,4),
                 "provider_calls":False,"journal_writes":False,"history_writes":False,
                 "ohlcv_selection_writes":False,"detail":detail,**saved}
        atomic_json(status_path,payload)
        print(f"{phase} | journal {saved['journal_events']}/{eligible} | "
              f"points {saved['points']} | backlog {payload['source_backlog']} | "
              f"inputs pending {len(refresh.pending)} | candles/history "
              f"{refresh.candle_reads}/{refresh.history_reads}",flush=True)

    try:
        publish("STARTING")
        while True:
            at=clock()
            if (at.astimezone(ET).date()!=series.day
                    or (previous_at is not None and at<previous_at)):
                raise ValueError("Live candle clock changed date or reversed")
            previous_at=at
            if at>=series.engine.closing+timedelta(minutes=10):
                raise ValueError("Live candle close-drain deadline exceeded")
            if sha256_file(plan_path)!=plan_hash:
                raise ValueError("Matched daily plan changed")
            cutoff=at-timedelta(seconds=DELAY_SECONDS)
            start=perf_counter()
            try:
                batch=source.read(cutoff=cutoff,prefix=series.prefix,limit=BATCH_EVENTS)
            except sqlite3.OperationalError as exc:
                if not any(word in str(exc).lower() for word in ("locked","busy")):
                    raise
                busy+=1
                publish("SOURCE_BUSY",str(exc))
                wait(REFRESH_SECONDS)
                continue
            eligible,committed=batch.eligible_events,batch.committed_events
            caught_up=publish_eligible(series,batch,refresh.pending,cutoff=cutoff,clock=clock)
            last_batch_seconds=perf_counter()-start
            if caught_up and clock()<series.engine.closing+timedelta(seconds=CLOSE_INPUT_GRACE_SECONDS):
                refresh.refresh(series)
            if (at>=series.engine.closing+timedelta(seconds=CLOSE_GRACE_SECONDS)
                    and caught_up and committed==eligible and not refresh.pending
                    and series.next_boundary>series.engine.closing):
                publish("ENDED_AT_CUTOFF","Delayed committed prefix drained; not a raw-journal audit")
                return 0
            if last_report is None or at-last_report>=timedelta(seconds=5):
                phase=("CATCHING_UP" if not caught_up else
                       "WAITING_FOR_OPEN" if at<series.engine.opening else "FOLLOWING")
                publish(phase)
                last_report=at
            wait(REFRESH_SECONDS if caught_up else .05)
    except KeyboardInterrupt:
        publish("STOPPED","Operator stopped only the candle-indicator experiment")
        return 0
    except Exception as exc:
        publish("FAILED",f"{type(exc).__name__}: {exc}")
        raise


def paths_for(day,run_id,*,root=ROOT):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}",run_id):
        raise ValueError("Run ID must be 1–40 letters, digits, underscores or hyphens")
    folder=Path(root).resolve()/"output"/"indicator-live-candle-qa"/str(day)
    return folder/f"{run_id}.sqlite3",folder/f"{run_id}-status.json"


def candle_identity():
    base=live_identity()
    for name in ("indicator_candle_series.py","indicator_candle_volume.py",
                 "indicator_live_candle_series.py","overlay_live_ohlcv.py"):
        base[name]=sha256_file(ROOT/"src"/"mb_market_data"/name)
    base["run_live_candle_indicator_series.py"]=sha256_file(Path(__file__))
    return base


def evidence_root(plan):
    expected=Path(plan["data_root"]).resolve()/"output"/"overlay_ohlcv_live"
    if (plan.get("overlay_ohlcv_enabled") is not True
            or Path(plan["overlay_ohlcv_evidence_root"]).resolve()!=expected.resolve()):
        raise ValueError("Require the exact live OHLCV evidence root in the daily plan")
    return expected.resolve()


def inspect_database(path,symbols):
    reader=LiveCandleSeriesReader(path)
    result={}
    for symbol in symbols:
        values={}
        for target in VOLUME_TARGETS:
            with_series=list(reader.iter_series(symbol,target))
            point=with_series[-1] if with_series else None
            values[target]={"points":len(with_series),"value":point.result.value if point else None,
                            "status":point.result.status if point else None,
                            "reason":point.result.reason if point else None,
                            "data_through_utc":point.result.through_utc.isoformat()
                                if point and point.result.through_utc else None,
                            "published_at_utc":point.evaluated_at_utc.isoformat() if point else None}
        result[symbol]=values
    return {"committed":reader.summary(),"latest_published_results":result,
            "current_freshness_verified":False,"atomic_multi_series_snapshot":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path)
    parser.add_argument("--symbols",nargs="+",required=True)
    parser.add_argument("--run-id",default="pilot1")
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--inspect-db",type=Path)
    args=parser.parse_args(argv)
    try:
        symbols=tuple(sorted(_symbol(s) for s in args.symbols))
        if not 1<=len(symbols)<=MAX_SYMBOLS or len(set(symbols))!=len(symbols):
            raise ValueError("Select one to three distinct qualification symbols")
        if args.inspect_db is not None:
            if args.plan_file is not None or args.live:
                raise ValueError("Inspect mode is separate from launch")
            print(json.dumps(inspect_database(args.inspect_db,symbols),indent=2))
            return 0
        if args.plan_file is None:
            raise ValueError("Require the exact daily controller plan")
        path=Path(args.plan_file).resolve()
        plan_hash=sha256_file(path)
        path,plan,day,journal,bounds,lookup=load_plan(path)
        if sha256_file(path)!=plan_hash:
            raise ValueError("Daily plan changed during validation")
        root=evidence_root(plan)
        db,status=paths_for(day,args.run_id)
        data=Path(plan["data_root"]).resolve()
        if any(p.resolve().is_relative_to(data) or not p.resolve().is_relative_to(ROOT.resolve())
               for p in (db,status)):
            raise ValueError("Derived outputs must be inside the isolated checkout, outside daily data")
        config=live_candle_configuration(session_date=day,session_open=bounds[0],
            session_close=bounds[1],symbols=symbols,source_identity={
                "journal_path":str(journal),"plan_sha256":plan_hash,
                "opening_sha256":plan["opening_content_sha256"],
                "ohlcv_evidence_root":str(root),"processing_delay_seconds":DELAY_SECONDS,
                "candle_refresh_seconds":REFRESH_SECONDS,
                "history_refresh_seconds_per_lookup":HISTORY_SECONDS,
            },implementation_identity=candle_identity())
        if not args.live:
            print(json.dumps({"result":"PLAN_ONLY","session_date":str(day),"symbols":symbols,
                "journal":str(journal),"ohlcv_evidence_root":str(root),
                "database":str(db),"status_file":str(status),
                "output_exists":db.exists() or status.exists(),"provider_calls":False,
                "production_writes":False},indent=2))
            return 0
        at=now()
        if at.astimezone(ET).date()!=day or at>=bounds[1]+timedelta(seconds=CLOSE_GRACE_SECONDS):
            raise ValueError("Live launch requires today's matched operating window")
        source=CommittedIndicatorSource(journal,session_date=day,opening_sha256=plan["opening_content_sha256"])
        with operation_lock("indicator-live-candle:"+str(db.resolve()).casefold()):
            if db.exists() or status.exists():
                raise FileExistsError("Run ID already has retained evidence; do not overwrite")
            db.parent.mkdir(parents=True,exist_ok=True)
            with LiveCandleSeries(db,config=config) as series:
                refresh=LocalInputRefresh(LiveOHLCVReader(root,session_date=day),lookup)
                return pilot(series,source,refresh,plan_path=path,plan_hash=plan_hash,status_path=status)
    except Exception as exc:
        print("LIVE CANDLE INDICATOR PILOT:",type(exc).__name__+":",exc,file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
