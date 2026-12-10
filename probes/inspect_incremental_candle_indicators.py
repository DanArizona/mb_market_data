"""Compare opt-in candle indicators against retained, completed-session evidence.

Read an exact inactive daily plan, replay complete schema-v2 events once, and
use the existing historical Overlay's validated OHLCV source selection.
Compare #2-5 and their inputs to the selected-symbol full-prefix oracle at
inclusive completed five-minute boundaries. No provider calls, journal writes,
history preparation, or derived persistence. Retrospective policy only.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "probes")]

from inspect_incremental_quote_engine import read_finished_plan, ReadOnlyStore
from mb_market_data.incremental_quote_engine import IncrementalQuoteEngine, VOLUME_TARGETS
from mb_market_data.observation_overlay import ObservationOverlayProjector, OHLCV_INTERVAL
from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader
from mb_market_data.overlay_indicators import build_volume_indicator_snapshot
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader, MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import HIERARCHY_SCHEMA_VERSION


def result_payload(result):
    return {
        "value": result.value, "status": result.status, "unit": result.unit,
        "through_utc": result.through_utc.isoformat() if result.through_utc else None,
        "reason": result.reason,
    }


def compare_candle_events(events, *, day, bounds, lookup, caches,
                          poll_seconds_by_run, checkpoint_minutes=5):
    """Compare exact result records, not just numbers; require numeric evidence."""
    if (type(checkpoint_minutes) is not int or checkpoint_minutes < 5
            or checkpoint_minutes % 5):
        raise ValueError("Checkpoint minutes must be a positive multiple of five")
    symbols = tuple(caches)
    if not symbols or any(not s or s != s.strip().upper() for s in symbols):
        raise ValueError("Select canonical symbols")
    opening, closing = bounds
    engine = IncrementalQuoteEngine(
        session_date=day, session_open=opening, session_close=closing,
        active_targets=VOLUME_TARGETS, poll_seconds_by_run=poll_seconds_by_run,
    )
    oracles = {s: ObservationOverlayProjector(
        symbol=s, session_date=day, cache=caches[s],
        poll_seconds_by_run=poll_seconds_by_run,
    ) for s in symbols}
    references = {}
    observations = Counter()
    checks = Counter()
    numeric = {s: Counter() for s in symbols}
    quality = {s: {t: Counter() for t in VOLUME_TARGETS} for s in symbols}
    last = {}
    mismatch_count = 0
    mismatches = []
    event_count = membership_events = acquisitions = total_observations = 0
    next_check = opening + timedelta(minutes=checkpoint_minutes)
    interval = timedelta(minutes=checkpoint_minutes)
    # Include the actual close even when a user-specified interval does not divide
    # the session length. Never compare a future boundary or expose a later quote.
    next_check = min(next_check, closing)
    timings = Counter()

    def compare(instant):
        nonlocal mismatch_count
        start = perf_counter()
        for symbol in symbols:
            if symbol not in references:
                continue
            actual = engine.evaluate(symbol, at=instant)
            source = oracles[symbol].snapshot(instant)
            baseline, error = references[symbol]
            expected = build_volume_indicator_snapshot(
                source, session_open=opening, session_close=closing,
                baseline=baseline, baseline_error=error,
            )
            expected_results = dict(zip(VOLUME_TARGETS, (
                expected.overnight.turnover, expected.volume,
                expected.turnover, expected.relative_volume,
            )))
            checks[symbol] += 1
            for target in VOLUME_TARGETS:
                result = actual.results[target]
                quality[symbol][target][result.status] += 1
                if result.value is not None:
                    numeric[symbol][target] += 1
            pairs = [
                (target, actual.results[target], expected_results[target])
                for target in VOLUME_TARGETS
            ] + [
                ("overnight_volume", actual.candle_inputs.overnight, expected.overnight.volume),
                ("regular_volume", actual.candle_inputs.regular, expected.volume),
                ("shares", (actual.shares_reference.value, actual.shares_reference.observed_at_utc,
                            actual.shares_reference.acquisition_id),
                 (expected.shares_outstanding, expected.shares_observed_at_utc,
                  expected.shares_acquisition_id)),
                ("candle_source", (actual.candle_source_id, actual.candle_received_at_utc),
                 (expected.source_id, expected.source_received_at_utc)),
                ("historical_point", actual.cumulative_history_point, expected.baseline_point),
                ("tier", actual.tier, source.current_band),
            ]
            for field, observed, wanted in pairs:
                if observed != wanted:
                    mismatch_count += 1
                    if len(mismatches) < 10:
                        mismatches.append({
                            "at": instant.isoformat(), "symbol": symbol, "field": field,
                            "incremental": repr(observed)[:800], "reference": repr(wanted)[:800],
                        })
            last[symbol] = {
                "evaluated_at": instant.isoformat(), "tier": str(actual.tier),
                "shares_outstanding": actual.shares_reference.value,
                "overnight_volume": actual.candle_inputs.overnight.value,
                "results": {t: result_payload(actual.results[t]) for t in VOLUME_TARGETS},
            }
        timings["comparison_seconds"] += perf_counter() - start

    def advance_boundary():
        nonlocal next_check
        next_check = (min(next_check + interval, closing)
                      if next_check < closing else None)

    started = perf_counter()
    iterator = iter(events)
    while True:
        tick = perf_counter()
        try:
            event = next(iterator)
        except StopIteration:
            timings["journal_iteration_seconds"] += perf_counter() - tick
            break
        timings["journal_iteration_seconds"] += perf_counter() - tick
        # Evaluate before a later event, so exact-time ties are all applied
        # before that boundary is checked. No use of future journal evidence.
        while next_check is not None and next_check < event.available_at_utc:
            compare(next_check)
            advance_boundary()
        event_count += 1
        tick = perf_counter()
        engine.apply(event)
        timings["engine_apply_seconds"] += perf_counter() - tick
        if isinstance(event, MembershipRevisionEvent):
            membership_events += 1
            tracked = set(engine.tracked_symbols)
            for symbol in symbols:
                if symbol in references or symbol not in tracked:
                    continue
                tick = perf_counter()
                baseline = error = None
                try:
                    baseline = lookup(symbol, day)
                except (OSError, ValueError, sqlite3.DatabaseError) as exc:
                    error = str(exc)
                engine.update_candle_volume(symbol, caches[symbol])
                engine.update_history_reference(symbol, baseline, error=error)
                references[symbol] = (baseline, error)
                timings["input_install_seconds"] += perf_counter() - tick
        elif isinstance(event, QuoteAcquisitionEvent):
            acquisitions += 1
            total_observations += len(event.observations)
            for row in event.observations:
                if row.symbol in caches:
                    observations[row.symbol] += 1
        tick = perf_counter()
        for projector in oracles.values():
            projector.apply(event)
        timings["oracle_update_seconds"] += perf_counter() - tick

    while next_check is not None:
        compare(next_check)
        advance_boundary()

    numeric_totals = {t: sum(numeric[s][t] for s in symbols) for t in VOLUME_TARGETS}
    uncovered = [s for s in symbols if not checks[s] or not observations[s]]
    missing_targets = [t for t in VOLUME_TARGETS if not numeric_totals[t]]
    verdict = "FAIL" if mismatch_count else "INCOMPLETE" if (
        uncovered or missing_targets or not total_observations
    ) else "PASS"
    return {
        "result": verdict, "session_date": str(day),
        "reference_policy": "retrospective_saved_evidence_not_original_live_availability",
        "checkpoint_minutes": checkpoint_minutes,
        "events": event_count, "membership_events": membership_events,
        "quote_acquisitions": acquisitions, "quote_observations": total_observations,
        "selected_quote_observations": dict(observations),
        "compared_checkpoints_by_symbol": dict(checks),
        "numeric_comparisons_by_symbol": {
            s: {t: numeric[s][t] for t in VOLUME_TARGETS} for s in symbols
        },
        "numeric_comparisons_by_target": numeric_totals,
        "status_counts_by_symbol": {
            s: {t: dict(quality[s][t]) for t in VOLUME_TARGETS} for s in symbols
        },
        "uncovered_symbols": uncovered, "targets_without_numeric_comparisons": missing_targets,
        "mismatches": mismatch_count, "first_mismatches": mismatches,
        "final_comparisons": last,
        "timings_seconds": {**{k: round(v, 6) for k,v in timings.items()},
                            "total_wall_seconds": round(perf_counter() - started, 6)},
        "provider_calls": False, "journal_writes": False, "history_writes": False,
        "persistence_tested": False, "live_collection_impact_tested": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file", type=Path, required=True)
    parser.add_argument("--historical-evidence-root", type=Path, required=True)
    parser.add_argument("--compare-symbols", nargs="+", required=True)
    parser.add_argument("--checkpoint-minutes", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        day, journal, bounds, lookup = read_finished_plan(args.plan_file)
        plan = json.loads(args.plan_file.read_text(encoding="utf-8"))
        reader = QuoteJournalReplayReader(journal)
        if reader.schema_version != HIERARCHY_SCHEMA_VERSION or reader.session_date != day:
            raise ValueError("Require a matching schema-v2 daily journal")
        reader.store = ReadOnlyStore(journal, session_date=day, schema_version=reader.schema_version)
        evidence = HistoricalEvidenceReader(
            args.historical_evidence_root, session_date=day, opens=bounds[0], closes=bounds[1],
            market_data_root=plan["data_root"],
            live_ohlcv_root=plan.get("overlay_ohlcv_evidence_root"),
        )
        symbols = tuple(dict.fromkeys(s.strip().upper() for s in args.compare_symbols))
        selected = {s: evidence.for_symbol(s) for s in symbols}
        caches = {s: item.cache for s,item in selected.items()}
        report = compare_candle_events(
            reader.events(), day=day, bounds=bounds, lookup=lookup, caches=caches,
            poll_seconds_by_run=reader.poll_seconds_by_run(), checkpoint_minutes=args.checkpoint_minutes,
        )
        report["candle_sources"] = {
            s: {
                "kind": item.candle_source, "coverage": item.coverage_status,
                "source": item.cache.source if item.cache else None,
                "bars": len(item.cache.candles) if item.cache else 0,
                "request_start": item.cache.request_start_et.isoformat() if item.cache else None,
                "request_end": item.cache.request_end_et.isoformat() if item.cache else None,
                "received": item.cache.acquired_at_utc.isoformat() if item.cache else None,
                "raw_sha256": item.cache.source_payload_sha256 if item.cache else None,
            } for s,item in selected.items()
        }
    except Exception as error:
        print(json.dumps({"result": "ERROR", "error_type": type(error).__name__,
                          "detail": str(error)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
