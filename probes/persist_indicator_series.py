"""Materialize a finished session's derived series in an isolated QA database.

Never writes the source journal/history catalog and never acquires provider
data. The retrospective history-reference policy matches the saved-session
comparison probe. Every affected-symbol evaluation is retained, not just
numerically valid results. No live controller or Overlay integration.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"probes")]

from inspect_incremental_quote_engine import read_finished_plan, ReadOnlyStore
from mb_market_data.incremental_quote_engine import IncrementalQuoteEngine, INITIAL_TARGETS, NORMALIZED_TARGET
from mb_market_data.indicator_series_store import IndicatorSeriesWriter, IndicatorSeriesReader, configuration, verify_generation
from mb_market_data.observation_overlay import sha256_file
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader, MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import HIERARCHY_SCHEMA_VERSION
from mb_market_data.quote_volume_indicators import ROLLING_SECONDS_OPTIONS


def source_identity(plan_file,journal):
    files={"plan":sha256_file(plan_file),"journal":sha256_file(journal)}
    wal=journal.with_name(journal.name+"-wal")
    # Include retained nonempty WAL bytes, if any. A physical checkpoint
    # during this offline build is conservatively treated as an input change.
    if wal.exists() and wal.stat().st_size:
        files["journal_wal"]=sha256_file(wal)
    return {"journal_path":str(journal),"sha256":files}


def implementation_identity():
    modules=("incremental_quote_engine.py","indicator_core.py","quote_volume_indicators.py",
             "price_range_indicators.py","indicator_history_reference.py","indicator_inputs.py","indicator_series_store.py",
             "quote_journal_replay.py","quote_observation_store.py","observation_overlay.py",
             "history_stats.py","indicator_session.py","reported_volume.py")
    root=ROOT/"src"/"mb_market_data"
    return {**{name:sha256_file(root/name) for name in modules},
            "persist_indicator_series.py":sha256_file(Path(__file__)),
            "inspect_incremental_quote_engine.py":sha256_file(ROOT/"probes"/"inspect_incremental_quote_engine.py")}


def persist_events(events,*,engine,writer,lookup):
    """Stream once, pin each symbol's reference on first admission."""
    timing=Counter()
    history_quality=Counter()
    normalized_quality=Counter()
    loaded=set()
    observations=acquisitions=memberships=evaluations=0
    iterator=iter(events)
    start=perf_counter()
    while True:
        tick=perf_counter()
        try:
            event=next(iterator)
        except StopIteration:
            timing["journal_iteration_seconds"]+=perf_counter()-tick
            break
        timing["journal_iteration_seconds"]+=perf_counter()-tick
        tick=perf_counter()
        affected=engine.apply(event)
        timing["engine_seconds"]+=perf_counter()-tick
        if isinstance(event,MembershipRevisionEvent):
            memberships+=1
            for symbol in engine.active_symbols:
                if symbol in loaded:
                    continue
                tick=perf_counter()
                baseline=error=None
                try:
                    baseline=lookup(symbol,engine.session_date)
                except (OSError,ValueError,sqlite3.DatabaseError) as exc:
                    error=str(exc)
                reference=engine.update_history_reference(symbol,baseline,error=error)
                history_quality[reference.status]+=1
                loaded.add(symbol)
                timing["history_seconds"]+=perf_counter()-tick
        elif isinstance(event,QuoteAcquisitionEvent):
            acquisitions+=1
            observations+=len(event.observations)
        tick=perf_counter()
        snapshots=tuple(engine.evaluate(symbol) for symbol in affected)
        for snapshot in snapshots:
            normalized_quality[snapshot.results[NORMALIZED_TARGET].status]+=1
        evaluations+=len(snapshots)
        timing["engine_seconds"]+=perf_counter()-tick
        tick=perf_counter()
        writer.append(event,snapshots)
        timing["persistence_seconds"]+=perf_counter()-tick
    timing["stream_wall_seconds"]=perf_counter()-start
    return {"quote_acquisitions":acquisitions,"membership_events":memberships,
            "quote_observations":observations,"symbol_evaluations":evaluations,
            "history_lookups":len(loaded),"history_reference_quality":dict(history_quality),
            "normalized_evaluation_status_counts":dict(normalized_quality),
            "timing":dict(timing)}


def sample_readback(path,symbols):
    reader=IndicatorSeriesReader(path)
    result={}
    for symbol in symbols:
        symbol=symbol.strip().upper()
        if not symbol:
            raise ValueError("Empty inspection symbol")
        results={}
        for target in INITIAL_TARGETS:
            count=0
            last=None
            status_counts=Counter()
            for point in reader.iter_series(symbol,target):
                count+=1
                status_counts[point.result.status]+=1
                last=point
            results[target]={"points":count,"statuses":dict(status_counts),
                "last":None if last is None else {
                    "event":last.event_id,"evaluated_at_utc":last.evaluated_at_utc.isoformat(),
                    "tier":last.tier,"value":last.result.value,"unit":last.result.unit,
                    "status":last.result.status,
                    "through_utc":last.result.through_utc.isoformat() if last.result.through_utc else None}}
        result[symbol]=results
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path,required=True)
    parser.add_argument("--rolling-seconds",type=int,choices=ROLLING_SECONDS_OPTIONS,default=60)
    parser.add_argument("--inspect-symbols",nargs="+",default=["MSFT"])
    parser.add_argument("--compare-db",type=Path,
                        help="Optional completed earlier generation; compare logical hashes")
    args=parser.parse_args(argv)
    path=None
    try:
        started=perf_counter()
        plan=args.plan_file.resolve()
        day,journal,bounds,lookup=read_finished_plan(plan)
        tick=perf_counter()
        source=source_identity(plan,journal)
        source_check_seconds=perf_counter()-tick
        reader=QuoteJournalReplayReader(journal)
        if reader.schema_version!=HIERARCHY_SCHEMA_VERSION or reader.session_date!=day:
            raise ValueError("Require matching finished schema-v2 journal")
        reader.store=ReadOnlyStore(journal,session_date=day,schema_version=reader.schema_version)
        engine=IncrementalQuoteEngine(session_date=day,session_open=bounds[0],session_close=bounds[1],
            rolling_seconds=args.rolling_seconds,poll_seconds_by_run=reader.poll_seconds_by_run())
        config=configuration(session_date=day,session_open=bounds[0],session_close=bounds[1],
            rolling_seconds=args.rolling_seconds,source_identity=source,
            implementation_identity=implementation_identity())
        directory=ROOT/"output"/"indicator-series-qa"
        directory.mkdir(parents=True,exist_ok=True)
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        path=directory/f"{day}-N{args.rolling_seconds}-{stamp}-{uuid4().hex[:8]}.sqlite3"
        with IndicatorSeriesWriter(path,config=config) as writer:
            report=persist_events(reader.events(),engine=engine,writer=writer,lookup=lookup)
            tick=perf_counter()
            # Reconfirm final session evidence and source file hashes before sealing.
            read_finished_plan(plan)
            if source_identity(plan,journal)!=source:
                raise ValueError("Source journal/plan changed during generation; retain incomplete output")
            source_check_seconds+=perf_counter()-tick
            tick=perf_counter()
            summary=writer.finish()
            seal_verify_seconds=perf_counter()-tick
            commit_count,commit_seconds=writer.commit_count,writer.commit_seconds
        tick=perf_counter()
        samples=sample_readback(path,args.inspect_symbols)
        readback_seconds=perf_counter()-tick
        expected=report["symbol_evaluations"]*len(INITIAL_TARGETS)
        checked_symbols=all(all(v["points"] for v in s.values()) for s in samples.values())
        same=None
        if args.compare_db:
            previous=verify_generation(args.compare_db)
            same=previous["generation_sha256"]==summary["generation_sha256"]
        passed=summary["points"]==expected and checked_symbols and same is not False
        report.update(result="PASS" if passed else "FAIL",session_date=str(day),
            database=str(path),database_bytes=path.stat().st_size,expected_points=expected,
            summary=summary,checked_symbols_present=checked_symbols,readback=samples,
            logical_generation_matches_comparison=same,
            transaction_commits=commit_count,transaction_commit_seconds=round(commit_seconds,6),
            source_check_seconds=round(source_check_seconds,6),seal_and_full_readback_seconds=round(seal_verify_seconds,6),
            selected_series_read_seconds=round(readback_seconds,6),
            total_wall_seconds=round(perf_counter()-started,6),
            all_rows_digest_verified=True,provider_calls=False,journal_writes=False,history_writes=False,
            derived_database_written=True,source_unchanged=True,live_collection_impact_tested=False)
        report["timing"]={k:round(v,6) for k,v in report["timing"].items()}
        print(json.dumps(report,indent=2))
        return 0 if passed else 1
    except Exception as error:
        print(json.dumps({"result":"ERROR","error_type":type(error).__name__,"detail":str(error),
                          "database":str(path) if path else None},indent=2))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
