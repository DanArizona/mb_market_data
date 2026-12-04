"""Independent, optional live indicator experiment; no credentials or provider calls.

Use an exact daily plan, a delayed read-only journal tail and a separate QA
WAL database. Ctrl+C stops this process only. Resume explicitly with the
same configuration and code after interruption. No daily controller actions.
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from time import monotonic, perf_counter, sleep

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"probes")]

from mb_market_data.acquisition_health import atomic_json, operation_lock
from mb_market_data.indicator_session import load_indicator_session_bounds, load_indicator_history_reader
from mb_market_data.indicator_live_source import CommittedIndicatorSource
from mb_market_data.indicator_live_series import LiveIndicatorSeries, LiveIndicatorReader, live_configuration, reference_update
from mb_market_data.indicator_series_store import _json, _us, _time
from mb_market_data.observation_overlay import ET, sha256_file
from mb_market_data.overlay_session_catalog import inspect_session
from mb_market_data.quote_volume_indicators import ROLLING_SECONDS_OPTIONS
from persist_indicator_series import implementation_identity

UTC=timezone.utc
DELAY_SECONDS=10
REFRESH_SECONDS=2
REFERENCE_BATCH=8
BATCH_EVENTS=16
CLOSE_GRACE_SECONDS=120


def now():
    return datetime.now(UTC)


class ReferenceRefresh:
    """Bounded rotating local lookups, no acquisition.

    New members are prioritized, then existing members are revisited. Apply a
    change only at a later eligible event for that symbol, never in the past.
    A reader error removes a known denominator at its next eligible event.
    """
    def __init__(self,lookup,*,clock=now,priority=()):
        self.lookup=lookup
        self.clock=clock
        self.priority=tuple(priority)
        self.roster=set()
        self.queue=deque()
        self.pending={}
        self.lookups=0
        self.errors=0

    def refresh(self,series,*,limit=REFERENCE_BATCH):
        active=set(series.engine.active_symbols)
        new=active-self.roster
        self.queue=deque(s for s in self.queue if s in active and s not in new)
        # New Hot/Focus first, and explicit seeds at the front of initial roster.
        tiers=series.engine._tiers
        rank={"hot":0,"focus":1,"uni":2}
        ordering=sorted(new,key=lambda s:(s not in self.priority,rank[str(tiers[s])],s))
        self.queue.extendleft(reversed(ordering))
        self.roster=active
        for symbol in set(self.pending)-active:
            del self.pending[symbol]
        started=perf_counter()
        for index in range(min(limit,len(self.queue))):
            if index and perf_counter()-started>=.5:
                break  # cooperative budget; one lookup itself may be slower
            symbol=self.queue.popleft()
            baseline=error=None
            try:
                baseline=self.lookup(symbol,series.engine.session_date)
            except (OSError,ValueError,sqlite3.DatabaseError) as exc:
                error=str(exc)
                self.errors+=1
            observed=self.clock()
            self.lookups+=1
            item=reference_update(symbol,baseline,error,observed)
            payload=_json((item["baseline"],item["error"]))
            previous=series.reference_payloads.get(symbol,_json((None,None)))
            if payload==previous:
                self.pending.pop(symbol,None)
            elif (symbol not in self.pending or
                  _json((self.pending[symbol]["baseline"],self.pending[symbol]["error"]))!=payload):
                self.pending[symbol]=item
            self.queue.append(symbol)

    def choose(self,event,affected):
        boundary=_us(event.available_at_utc)
        selected=[]
        for symbol in affected:
            item=self.pending.get(symbol)
            if item is None or item["observed_us"]>boundary:
                continue
            prepared=item["baseline"]["prepared_at_utc"] if item["baseline"] is not None else None
            if prepared is not None and _us(datetime.fromisoformat(prepared))>boundary:
                continue
            selected.append(self.pending.pop(symbol))
        return selected


def load_plan(path):
    path=Path(path).resolve()
    plan=json.loads(path.read_text(encoding="utf-8"))
    day=date.fromisoformat(plan["session_date"])
    session=inspect_session(plan["data_root"],day)
    if Path(session.plan_path).resolve()!=path:
        raise ValueError("Supply the exact matched daily controller plan")
    journal=Path(session.journal_path).resolve()
    bounds=load_indicator_session_bounds(journal,day)
    lookup=load_indicator_history_reader(journal,day)
    if bounds is None or lookup is None:
        raise ValueError("Missing matched session bounds/history reader")
    return path,plan,day,journal,bounds,lookup


def live_identity():
    result=implementation_identity()
    for name in ("indicator_live_source.py","indicator_live_series.py","acquisition_health.py","sampling_membership.py"):
        result[name]=sha256_file(ROOT/"src"/"mb_market_data"/name)
    result["run_live_indicator_series.py"]=sha256_file(Path(__file__))
    return result


def paths_for(day,seconds):
    folder=ROOT/"output"/"indicator-live-qa"/str(day)
    return folder/f"N{seconds}.sqlite3",folder/f"N{seconds}-status.json"


def pilot(series,source,reference,*,plan_path,plan_hash,status_path,clock=now,wait=sleep):
    """Run until interrupted or close grace and a drained delayed prefix.

    Source SQLite BUSY is retried in this reader only. Any other integrity or
    persistence failure ends the experiment. No automatic process restart.
    """
    last_report=0.0
    last_history=0.0
    eligible=committed=0
    next_phase="STARTING"
    latest_batch_seconds=0.0

    def publish(phase,detail=None):
        at=clock()
        # During recovery, report durable prefix separately; do not pretend
        # recovered state is ready for new evaluation before verification.
        durable=max(len(series.prefix),len(series.durable_prefix))
        watermark=series.engine.watermark
        payload={"phase":phase,"pid":os.getpid(),"observed_at_utc":at.isoformat(),
                 "database":str(series.path),"durable_events":durable,"verified_events":len(series.prefix),
                 "verified_points":series.point_count,"source_eligible_events":eligible,
                 "source_committed_events":committed,"backlog":max(0,eligible-len(series.prefix)),
                 "last_event_utc":watermark.isoformat() if watermark else None,
                 "event_age_seconds":round((at-watermark).total_seconds(),3) if watermark else None,
                 "active_symbols":len(series.engine.active_symbols),"reference_lookups":reference.lookups,
                 "reference_errors":reference.errors,"pending_reference_changes":len(reference.pending),
                 "processing_delay_seconds":DELAY_SECONDS,"latest_batch_seconds":round(latest_batch_seconds,4),
                 "detail":detail,"provider_calls":False,"raw_journal_writes":False,
                 "last_values_are_event_time_results_not_current_freshness":True}
        atomic_json(status_path,payload)
        print(f"{phase} | verified {len(series.prefix)}/{eligible} events | "
              f"{series.point_count} points | backlog {payload['backlog']} | "
              f"event age {payload['event_age_seconds']}s | history {reference.lookups} reads",flush=True)

    try:
        publish("RECOVERING" if not series.recovered else "STARTING")
        while True:
            at=clock()
            if at.astimezone(ET).date()!=series.engine.session_date:
                raise ValueError("Live pilot is restricted to the matched ET session date")
            if sha256_file(plan_path)!=plan_hash:
                raise ValueError("Matched daily plan changed")
            try:
                # On resume first verify the whole durable header prefix,
                # then reconstruct exact stored event/reference state in order.
                prefix=series.prefix
                cutoff=at-timedelta(seconds=DELAY_SECONDS)
                started=perf_counter()
                batch=source.read(cutoff=cutoff,prefix=prefix,limit=BATCH_EVENTS)
                eligible,committed=batch.eligible_events,batch.committed_events
                if eligible<len(series.durable_prefix):
                    raise ValueError("Source lacks complete previously committed prefix")
            except sqlite3.OperationalError as exc:
                if not any(word in str(exc).lower() for word in ("locked","busy")):
                    raise
                publish("SOURCE_BUSY",str(exc))
                wait(REFRESH_SECONDS)
                continue
            series.engine.register_poll_cadence(batch.poll_seconds_by_run)
            remaining=list(batch.events)
            while remaining and not series.recovered:
                series.recover_event(remaining.pop(0))
            if remaining:
                series.append_batch(remaining,observed_at=at,choose_updates=reference.choose)
            latest_batch_seconds=perf_counter()-started
            caught_up=len(series.prefix)==eligible
            # A full catch-up runs without history lookups; once at the live
            # delayed edge, perform only a bounded batch of local catalog reads.
            if series.recovered and caught_up and monotonic()-last_history>=REFRESH_SECONDS:
                reference.refresh(series)
                last_history=monotonic()
            next_phase=("RECOVERING" if not series.recovered else
                        "CATCHING_UP" if not caught_up else
                        "WAITING_FOR_OPEN" if at<series.engine.opening else "FOLLOWING")
            if monotonic()-last_report>=5:
                publish(next_phase)
                last_report=monotonic()
            if at>=series.engine.closing+timedelta(seconds=CLOSE_GRACE_SECONDS) and caught_up and committed==eligible:
                publish("ENDED_AT_CUTOFF","Delayed prefix drained; not a daily journal completeness audit")
                return 0
            if at>=series.engine.closing+timedelta(minutes=10):
                raise ValueError("Experimental close-drain deadline exceeded")
            # Bounded catch-up batches release source connections before every
            # derived write, and yield briefly to other desktop processes.
            wait(REFRESH_SECONDS if caught_up else .05)
    except KeyboardInterrupt:
        publish("STOPPED","Operator stopped only this experimental process")
        return 0
    except Exception as exc:
        publish("FAILED",type(exc).__name__+": "+str(exc))
        raise


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path)
    parser.add_argument("--rolling-seconds",type=int,choices=ROLLING_SECONDS_OPTIONS,default=60)
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--inspect-db",type=Path,help="Read-only committed result inspection; no worker")
    parser.add_argument("--symbol",default="MSFT")
    args=parser.parse_args(argv)
    try:
        if args.inspect_db:
            if args.plan_file or args.resume:
                raise ValueError("Inspect mode is separate from live launch")
            reader=LiveIndicatorReader(args.inspect_db)
            latest={}
            for target in reader.targets:
                count=0
                last=None
                for point in reader.iter_series(args.symbol.upper(),target):
                    count+=1
                    last=point
                latest[target]={"points":count,"value":last.result.value if last else None,
                    "status":last.result.status if last else None,
                    "through_utc":last.result.through_utc.isoformat() if last and last.result.through_utc else None,
                    "evaluated_at_utc":last.evaluated_at_utc.isoformat() if last else None}
            print(json.dumps({"committed":reader.summary(),"symbol":args.symbol.upper(),
                              "latest_event_time_results":latest,"current_freshness_verified":False},indent=2))
            return 0
        if args.plan_file is None:
            raise ValueError("--plan-file is required for the independent pilot")
        path,plan,day,journal,bounds,lookup=load_plan(args.plan_file)
        at=now()
        if at.astimezone(ET).date()!=day or at>=bounds[1]+timedelta(seconds=CLOSE_GRACE_SECONDS):
            raise ValueError("Pilot launch requires today's open operating window")
        db,status=paths_for(day,args.rolling_seconds)
        db.parent.mkdir(parents=True,exist_ok=True)
        plan_hash=sha256_file(path)
        config=live_configuration(session_date=day,session_open=bounds[0],session_close=bounds[1],
            rolling_seconds=args.rolling_seconds,source_identity={"journal_path":str(journal),
                "plan_sha256":plan_hash,"opening_sha256":plan["opening_content_sha256"],
                "delay_seconds":DELAY_SECONDS},implementation_identity=live_identity())
        source=CommittedIndicatorSource(journal,session_date=day,opening_sha256=plan["opening_content_sha256"])
        with operation_lock("indicator-live:"+str(db.resolve()).casefold()):
            with LiveIndicatorSeries(db,config=config,resume=args.resume) as series:
                reference=ReferenceRefresh(lookup,priority=plan.get("hot_seed_symbols",()))
                return pilot(series,source,reference,plan_path=path,plan_hash=plan_hash,status_path=status)
    except Exception as exc:
        print("LIVE INDICATOR PILOT:",type(exc).__name__+":",exc,file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
