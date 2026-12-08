"""Read-only, finished-session incremental indicator comparison and timing probe.

No provider access, collector, history preparation, or derived-series writes.
Use currently retained historical references under the existing Historical
availability model; do not claim to reconstruct the original live references.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.incremental_quote_engine import IncrementalQuoteEngine, NORMALIZED_TARGET
from mb_market_data.indicator_session import load_indicator_session_bounds, load_indicator_history_reader
from mb_market_data.observation_overlay import ObservationOverlayProjector
from mb_market_data.overlay_indicators import build_volume_indicator_snapshot
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader, QuoteAcquisitionEvent, MembershipRevisionEvent
from mb_market_data.quote_observation_store import QuoteObservationStore, HIERARCHY_SCHEMA_VERSION
from mb_market_data.quote_volume_indicators import ROLLING_SECONDS_OPTIONS


class ReadOnlyStore(QuoteObservationStore):
    """Enforce read-only SQLite connections for the existing replay reader."""
    def _connect(self, timeout_seconds=None):
        connection = sqlite3.connect(self.database_path.resolve().as_uri()+"?mode=ro",
                                     uri=True, timeout=5 if timeout_seconds is None else timeout_seconds)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
        except BaseException:
            connection.close()
            raise
        return connection


def read_finished_plan(path):
    path = Path(path).expanduser().resolve()
    plan = json.loads(path.read_text(encoding="utf-8"))
    day = date.fromisoformat(plan["session_date"])
    root = Path(plan["data_root"]).resolve()
    journal = Path(plan["journal"]).resolve()
    if path != root/"output"/"daily_session"/str(day)/"plan.json":
        raise ValueError("Supply the exact saved daily plan")
    if journal.parent.parent != root/"output":
        raise ValueError("Journal is outside the matched plan data root")
    status = json.loads((path.parent/"status.json").read_text(encoding="utf-8"))
    owner = json.loads((path.parent/"owner.json").read_text(encoding="utf-8"))
    workers = status.get("workers",{})
    if (status.get("session_date")!=str(day) or status.get("final_status") is not True
            or status.get("phase") not in ("FINISHED","FINISHED_WITH_FINDINGS")
            or not workers or any(w.get("exit_code") is None for w in workers.values())
            or owner.get("active") is not False or owner.get("pid")!=status.get("pid")):
        raise ValueError("Probe requires an inactive, finished daily session; do not attach to today's collectors")
    bounds = load_indicator_session_bounds(journal,day)
    lookup = load_indicator_history_reader(journal,day)
    if bounds is None or lookup is None:
        raise ValueError("Cannot resolve matching schedule and history catalog")
    return day,journal,bounds,lookup


def evaluate_events(events, *, day, bounds, lookup, poll_seconds_by_run,
                    compare_symbols, rolling_seconds=60, checkpoint_minutes=30):
    """One-pass processing; compare full-prefix results at sampled event boundaries."""
    if type(checkpoint_minutes) is not int or checkpoint_minutes<1:
        raise ValueError("Positive checkpoint interval required")
    symbols = tuple(dict.fromkeys(s.strip().upper() for s in compare_symbols))
    if not symbols or any(not s for s in symbols):
        raise ValueError("Select at least one comparison symbol")
    engine = IncrementalQuoteEngine(session_date=day,session_open=bounds[0],session_close=bounds[1],
                                    rolling_seconds=rolling_seconds,poll_seconds_by_run=poll_seconds_by_run)
    oracles = {s:ObservationOverlayProjector(cache=None,symbol=s,session_date=day,
                                          poll_seconds_by_run=poll_seconds_by_run) for s in symbols}
    loaded = set()
    comparison_history = {}
    history_quality = Counter()
    quality = Counter()
    checked = Counter()
    compared_numeric_normalized = Counter()
    compared_numeric_rolling = Counter()
    compared_numeric_range = Counter()
    compared_numeric_shares = Counter()
    mismatches = []
    mismatch_count = 0
    event_count = acquisitions = memberships = observations = evaluations = 0
    retained = {}
    retained_total = peak_retained = 0
    next_checkpoint = bounds[0]+timedelta(minutes=checkpoint_minutes)
    interval = timedelta(minutes=checkpoint_minutes)
    last_check_event = 0
    timings = Counter()
    max_quote_calc = 0.0

    def compare():
        nonlocal mismatch_count,last_check_event
        start = perf_counter()
        instant = engine.watermark
        tracked = set(engine.tracked_symbols)
        for symbol,projector in oracles.items():
            if symbol not in tracked:
                continue
            actual = engine.evaluate(symbol,at=instant)
            if not actual.observed_outcomes:
                continue
            baseline,error = comparison_history.get(symbol,(None,None))
            expected = build_volume_indicator_snapshot(
                projector.snapshot(instant),session_open=bounds[0],session_close=bounds[1],
                baseline=baseline,baseline_error=error,rolling_seconds=rolling_seconds,
            )
            checked[symbol]+=1
            if actual.rolling.volume.value is not None:
                compared_numeric_rolling[symbol]+=1
            if actual.results[NORMALIZED_TARGET].value is not None:
                compared_numeric_normalized[symbol]+=1
            if actual.price_ranges.range.value is not None:
                compared_numeric_range[symbol]+=1
            if actual.shares_reference.value is not None:
                compared_numeric_shares[symbol]+=1
            for name,a,b in (
                ("shares_reference", (actual.shares_reference.value, actual.shares_reference.observed_at_utc,
                                      actual.shares_reference.acquisition_id),
                 (expected.shares_outstanding, expected.shares_observed_at_utc, expected.shares_acquisition_id)),
                ("rolling",actual.rolling,expected.quote_counter.rolling),
                ("normalization",actual.results[NORMALIZED_TARGET],expected.rolling_daily_ratio),
                ("daily_point",actual.rolling_daily_point,expected.rolling_daily_point),
                ("ranges",actual.price_ranges,expected.price_ranges),
                ("tier",actual.tier,projector.snapshot(instant).current_band),
            ):
                if a!=b:
                    mismatch_count+=1
                    if len(mismatches)<10:
                        mismatches.append({"at":instant.isoformat(),"symbol":symbol,"field":name,
                                           "incremental":repr(a)[:600],"reference":repr(b)[:600]})
        last_check_event=event_count
        timings["comparison_seconds"]+=perf_counter()-start

    started = perf_counter()
    iterator = iter(events)
    while True:
        tick = perf_counter()
        try:
            event = next(iterator)
        except StopIteration:
            timings["journal_iteration_seconds"]+=perf_counter()-tick
            break
        timings["journal_iteration_seconds"]+=perf_counter()-tick
        event_count+=1
        tick=perf_counter()
        affected = engine.apply(event)
        apply_time=perf_counter()-tick
        if isinstance(event,MembershipRevisionEvent):
            memberships+=1
            timings["membership_engine_seconds"]+=apply_time
            for symbol in engine.active_symbols:
                if symbol in loaded:
                    continue
                tick=perf_counter()
                baseline=error=None
                try:
                    baseline=lookup(symbol,day)
                except (OSError,ValueError,sqlite3.DatabaseError) as exc:
                    error=str(exc)
                reference=engine.update_history_reference(symbol,baseline,error=error)
                timings["history_load_seconds"]+=perf_counter()-tick
                loaded.add(symbol)
                history_quality[reference.status]+=1
                if symbol in oracles:
                    comparison_history[symbol]=(baseline,error)
        elif isinstance(event,QuoteAcquisitionEvent):
            acquisitions+=1
            observations+=len(event.observations)
        tick=perf_counter()
        for symbol in affected:
            result=engine.evaluate(symbol)
            evaluations+=1
            quality[result.results[NORMALIZED_TARGET].status]+=1
            retained_total+=result.retained_counter_samples-retained.get(symbol,0)
            retained[symbol]=result.retained_counter_samples
        evaluation_time=perf_counter()-tick
        peak_retained=max(peak_retained,retained_total)
        if isinstance(event,QuoteAcquisitionEvent):
            elapsed=apply_time+evaluation_time
            timings["quote_engine_seconds"]+=elapsed
            max_quote_calc=max(max_quote_calc,elapsed)
        else:
            timings["membership_engine_seconds"]+=evaluation_time
        tick=perf_counter()
        for projector in oracles.values():
            projector.apply(event)
        timings["oracle_update_seconds"]+=perf_counter()-tick
        if engine.watermark>=next_checkpoint:
            compare()
            while next_checkpoint<=engine.watermark:
                next_checkpoint+=interval
    if event_count and last_check_event!=event_count:
        compare()
    total=perf_counter()-started
    uncovered=[s for s in symbols if not checked[s]]
    # Matching all-unavailable results alone is not numerical verification.
    numeric_coverage=bool(sum(compared_numeric_rolling.values()) and sum(compared_numeric_range.values()))
    passed=bool(observations and not uncovered and numeric_coverage and not mismatch_count)
    return {
        "result":"PASS" if passed else "FAIL",
        "session_date":str(day),"rolling_seconds":rolling_seconds,
        "reference_policy":"retrospective_saved_history_not_original_live_availability",
        "events":event_count,"membership_events":memberships,"quote_acquisitions":acquisitions,
        "quote_observations":observations,"symbol_evaluations":evaluations,
        "tracked_symbols":len(engine.tracked_symbols),"final_active_symbols":len(engine.active_symbols),
        "history_lookups":len(loaded),"history_reference_quality":dict(history_quality),
        "normalized_evaluation_status_counts":dict(quality),
        "peak_retained_counter_samples":peak_retained,"final_retained_counter_samples":retained_total,
        "compared_checkpoints_by_symbol":dict(checked),"uncovered_comparison_symbols":uncovered,
        "numeric_rolling_comparisons":dict(compared_numeric_rolling),
        "numeric_normalized_comparisons":dict(compared_numeric_normalized),
        "numeric_range_comparisons":dict(compared_numeric_range),
        "numeric_shares_reference_comparisons":dict(compared_numeric_shares),
        "shares_reference_numeric_parity_demonstrated":bool(sum(compared_numeric_shares.values())) and not mismatch_count,
        "normalized_numeric_parity_demonstrated":bool(sum(compared_numeric_normalized.values())) and not mismatch_count,
        "mismatches":mismatch_count,"first_mismatches":mismatches,
        "timings_seconds":{**{k:round(timings[k],6) for k in (
            "journal_iteration_seconds","history_load_seconds","quote_engine_seconds",
            "membership_engine_seconds","oracle_update_seconds","comparison_seconds")},
            "total_wall_seconds":round(total,6),"max_quote_acquisition_calculation_seconds":round(max_quote_calc,6)},
        "quote_observations_per_engine_second":round(observations/timings["quote_engine_seconds"],2)
            if timings["quote_engine_seconds"] else None,
        "provider_calls":False,"journal_writes":False,"history_writes":False,
        "persistence_tested":False,"live_collection_impact_tested":False,
    }


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path,required=True)
    parser.add_argument("--compare-symbols",nargs="+",required=True)
    parser.add_argument("--rolling-seconds",type=int,choices=ROLLING_SECONDS_OPTIONS,default=60)
    parser.add_argument("--checkpoint-minutes",type=int,default=30)
    args=parser.parse_args(argv)
    try:
        day,journal,bounds,lookup=read_finished_plan(args.plan_file)
        reader=QuoteJournalReplayReader(journal)
        if reader.schema_version!=HIERARCHY_SCHEMA_VERSION or reader.session_date!=day:
            raise ValueError("Require a matching schema-v2 daily journal")
        reader.store=ReadOnlyStore(journal,session_date=day,schema_version=reader.schema_version)
        report=evaluate_events(reader.events(),day=day,bounds=bounds,lookup=lookup,
            poll_seconds_by_run=reader.poll_seconds_by_run(),compare_symbols=args.compare_symbols,
            rolling_seconds=args.rolling_seconds,checkpoint_minutes=args.checkpoint_minutes)
    except Exception as error:
        print(json.dumps({"result":"ERROR","error_type":type(error).__name__,"detail":str(error)},indent=2))
        return 2
    print(json.dumps(report,indent=2))
    return 0 if report["result"]=="PASS" else 1


if __name__=="__main__":
    raise SystemExit(main())
