"""Materialize changed candle-indicator series from an inactive finished session.

Use fixed retrospective candle/history evidence, full causal journal replay and
inclusive five-minute evaluation boundaries. No provider calls or source writes.
New isolated output only; compare a second build by its logical generation hash.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "probes")]

from inspect_incremental_quote_engine import read_finished_plan, ReadOnlyStore
from persist_indicator_series import source_identity, implementation_identity
from mb_market_data.incremental_quote_engine import IncrementalQuoteEngine, VOLUME_TARGETS
from mb_market_data.indicator_candle_series import (
    CandleSeriesWriter, CandleSeriesReader, candle_configuration, verify_candle_generation,
)
from mb_market_data.indicator_series_store import _hash, _json, _us
from mb_market_data.observation_overlay import OHLCV_INTERVAL, _cache_payload, sha256_file
from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader, MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import HIERARCHY_SCHEMA_VERSION

SCHEDULE = "journal_events_then_inclusive_five_minute_boundary_v1"


def input_manifest(pinned):
    """Retain exact normalized inputs, not merely a mutable catalog pointer."""
    return json.loads(_json({
        s: {"candle":_cache_payload(cache) if cache is not None else None,
            "baseline":baseline.to_dict() if baseline is not None else None,
            "baseline_error":error}
        for s,(cache,baseline,error) in sorted(pinned.items())
    }))


def candle_implementation_identity():
    modules = ("indicator_candle_volume.py", "indicator_candle_series.py",
               "overlay_historical_evidence.py", "overlay_live_ohlcv.py",
               "overlay_halts.py")
    root = ROOT / "src" / "mb_market_data"
    return {
        **implementation_identity(),
        **{name:sha256_file(root/name) for name in modules},
        "persist_candle_indicator_series.py":sha256_file(Path(__file__)),
    }


def pin_inputs(symbols,day,evidence,lookup):
    pinned = {}
    for s in sorted(symbols):
        cache = evidence.for_symbol(s).cache
        baseline = error = None
        try:
            baseline = lookup(s,day)
        except (OSError,ValueError,sqlite3.DatabaseError) as exc:
            error = str(exc)
        pinned[s] = (cache,baseline,error)
    return pinned


def persist_candle_events(events,*,engine,writer,pinned):
    """Replay all journal events; evaluate selected symbols and clock boundaries.

    Source events at an exact boundary precede its clock evaluation. All source
    events (even those with no selected-symbol evaluation) enter the ledger.
    Install immutable retrospective inputs on first admission. Later membership
    changes retain the state, and boundary checks cover all tracked selected
    symbols, including any that have subsequently left the roster.
    """
    selected = set(pinned)
    if (tuple(engine.active_targets) != VOLUME_TARGETS or engine.live_mode
            or selected != writer.selected or engine.session_date != writer.day
            or _us(engine.opening) != writer.config["opening_us"]
            or _us(engine.closing) != writer.config["closing_us"]
            or writer.config["source_identity"].get("inputs") != input_manifest(pinned)
            or writer.config["source_identity"].get("schedule") != SCHEDULE):
        raise ValueError("Replay engine or pinned inputs differ from generation configuration")
    installed = set()
    observations = Counter()
    counts = Counter()
    timings = Counter()
    expected = []
    boundary = engine.opening + OHLCV_INTERVAL

    def publish(*,eid,kind,instant,source_hash,symbols):
        tick = perf_counter()
        snapshots = tuple(engine.evaluate(s,at=instant) for s in sorted(symbols))
        timings["engine_evaluate_seconds"] += perf_counter()-tick
        counts["symbol_evaluations"] += len(snapshots)
        tick = perf_counter()
        writer.append(event_id=eid,kind=kind,at=instant,source_hash=source_hash,
                      snapshots=snapshots)
        timings["persistence_seconds"] += perf_counter()-tick
        return snapshots

    def publish_boundary(instant):
        counts["boundary_events"] += 1
        snapshots = publish(eid=f"boundary:{_us(instant)}",kind="boundary",instant=instant,
                            source_hash=_hash((SCHEDULE,_us(instant))),symbols=installed)
        # Keep only the small boundary sample for independent readback;
        # publication checks include pre-admission absence as well.
        expected.append((instant,{
            s.symbol:{t:(s.results[t],str(s.tier)) for t in VOLUME_TARGETS}
            for s in snapshots
        }))

    started = perf_counter()
    iterator = iter(events)
    while True:
        tick = perf_counter()
        try:
            event = next(iterator)
        except StopIteration:
            timings["journal_iteration_seconds"] += perf_counter()-tick
            break
        timings["journal_iteration_seconds"] += perf_counter()-tick
        instant = event.available_at_utc
        while boundary <= engine.closing and boundary < instant:
            publish_boundary(boundary)
            boundary += OHLCV_INTERVAL
        tick = perf_counter()
        affected = engine.apply(event)
        timings["engine_apply_seconds"] += perf_counter()-tick
        if isinstance(event,MembershipRevisionEvent):
            counts["membership_events"] += 1
            kind,identity = "membership",event.revision
            for symbol in sorted((selected & set(engine.tracked_symbols))-installed):
                cache,baseline,error = pinned[symbol]
                tick = perf_counter()
                engine.update_candle_volume(symbol,cache)
                engine.update_history_reference(symbol,baseline,error=error)
                timings["input_install_seconds"] += perf_counter()-tick
                installed.add(symbol)
        elif isinstance(event,QuoteAcquisitionEvent):
            counts["quote_acquisitions"] += 1
            counts["quote_observations"] += len(event.observations)
            kind,identity = "quote",event.acquisition
            for row in event.observations:
                if row.symbol in selected:
                    observations[row.symbol] += 1
        else:
            raise ValueError("Unexpected journal event")
        counts["source_events"] += 1
        publish(eid="journal:"+event.event_id,kind=kind,instant=instant,
                source_hash=identity.content_sha256,symbols=selected & set(affected))
    while boundary <= engine.closing:
        publish_boundary(boundary)
        boundary += OHLCV_INTERVAL
    timings["stream_wall_seconds"] = perf_counter()-started
    return {
        **dict(counts),
        "selected_quote_observations":{s:observations[s] for s in sorted(selected)},
        "installed_symbols":sorted(installed),
        "timing":{k:round(v,6) for k,v in timings.items()},
    },expected


def point_payload(point):
    if point is None:
        return None
    r = point.result
    return {
        "event_id":point.event_id,"evaluated_at_utc":point.evaluated_at_utc.isoformat(),
        "tier":point.tier,"value":r.value,"unit":r.unit,"status":r.status,
        "reason":r.reason,"through_utc":r.through_utc.isoformat() if r.through_utc else None,
    }


def check_readback(path,expected,symbols):
    """Compare carried-forward stored results at every sampled boundary.

    The publication provenance is the reference at publication, not the most
    recent identical quote confirmation. Compare exact result records and tier.
    Independently exercise the reader's as-of query at the closing boundary.
    """
    reader = CandleSeriesReader(path)
    checked = Counter()
    numeric = Counter()
    mismatch_count = 0
    mismatches = []
    details = {}

    def mismatch(symbol,target,instant,actual,wanted):
        nonlocal mismatch_count
        mismatch_count += 1
        if len(mismatches) < 10:
            mismatches.append({
                "symbol":symbol,"target":target,"at":instant.isoformat(),
                "stored":repr(actual)[:600],"expected":repr(wanted)[:600],
            })

    for s in sorted(symbols):
        details[s] = {}
        for t in VOLUME_TARGETS:
            points = list(reader.iter_series(s,t))
            index = 0
            previous = None
            statuses = Counter(p.result.status for p in points)
            numeric_publications = sum(p.result.value is not None for p in points)
            count = numerical = 0
            for instant,results in expected:
                while index < len(points) and points[index].evaluated_at_utc <= instant:
                    previous = points[index]
                    index += 1
                actual = (previous.result,previous.tier) if previous is not None else None
                wanted = results.get(s,{}).get(t)
                if actual != wanted:
                    mismatch(s,t,instant,actual,wanted)
                if wanted is not None:
                    count += 1
                    numerical += wanted[0].value is not None
            final = reader.as_of(s,t,expected[-1][0]) if expected else None
            if expected and final != previous:
                mismatch(s,t,expected[-1][0],final,previous)
            checked[t] += count
            numeric[t] += numerical
            details[s][t] = {
                "published_points":len(points),"numeric_publications":numeric_publications,
                "publication_status_counts":dict(statuses),
                "boundary_comparisons":count,"numeric_boundary_comparisons":numerical,
                "close_as_of":point_payload(final),
            }
    return {
        "boundary_comparisons_by_target":{t:checked[t] for t in VOLUME_TARGETS},
        "numeric_boundary_comparisons_by_target":{t:numeric[t] for t in VOLUME_TARGETS},
        "readback_mismatches":mismatch_count,"first_readback_mismatches":mismatches,
        "readback":details,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path,required=True)
    parser.add_argument("--historical-evidence-root",type=Path,required=True)
    parser.add_argument("--symbols",nargs="+",required=True)
    parser.add_argument("--compare-db",type=Path,
                        help="Optional independently built complete candle generation")
    args = parser.parse_args(argv)
    path = None
    try:
        started = perf_counter()
        plan = args.plan_file.resolve()
        day,journal,bounds,lookup = read_finished_plan(plan)
        source = source_identity(plan,journal)
        raw_plan = json.loads(plan.read_text(encoding="utf-8"))
        reader = QuoteJournalReplayReader(journal)
        if reader.schema_version != HIERARCHY_SCHEMA_VERSION or reader.session_date != day:
            raise ValueError("Require matching finished schema-v2 journal")
        reader.store = ReadOnlyStore(journal,session_date=day,schema_version=reader.schema_version)
        symbols = tuple(sorted(set(s.strip().upper() for s in args.symbols)))
        if not symbols or any(not s for s in symbols):
            raise ValueError("Select nonempty symbols")
        evidence = HistoricalEvidenceReader(
            args.historical_evidence_root,session_date=day,opens=bounds[0],closes=bounds[1],
            market_data_root=raw_plan["data_root"],
            live_ohlcv_root=raw_plan.get("overlay_ohlcv_evidence_root"),
        )
        pinned = pin_inputs(symbols,day,evidence,lookup)
        config = candle_configuration(
            session_date=day,session_open=bounds[0],session_close=bounds[1],symbols=symbols,
            source_identity={**source,"inputs":input_manifest(pinned),"schedule":SCHEDULE},
            implementation_identity=candle_implementation_identity(),
        )
        engine = IncrementalQuoteEngine(
            session_date=day,session_open=bounds[0],session_close=bounds[1],
            active_targets=VOLUME_TARGETS,poll_seconds_by_run=reader.poll_seconds_by_run(),
        )
        directory = ROOT/"output"/"indicator-candle-series-qa"
        directory.mkdir(parents=True,exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        path = directory/f"{day}-{stamp}-{uuid4().hex[:8]}.sqlite3"
        with CandleSeriesWriter(path,config=config) as writer:
            report,expected = persist_candle_events(reader.events(),engine=engine,writer=writer,pinned=pinned)
            read_finished_plan(plan)
            if source_identity(plan,journal) != source:
                raise ValueError("Source journal/plan changed during generation")
            tick = perf_counter()
            summary = writer.finish()
            seal_seconds = perf_counter()-tick
        tick = perf_counter()
        checks = check_readback(path,expected,symbols)
        readback_seconds = perf_counter()-tick
        same = None
        if args.compare_db:
            previous = verify_candle_generation(args.compare_db)
            same = previous["generation_sha256"] == summary["generation_sha256"]
        numeric_missing = [t for t,n in checks["numeric_boundary_comparisons_by_target"].items() if not n]
        uncovered = [s for s in symbols if not report["selected_quote_observations"][s]
                     or s not in report["installed_symbols"]]
        counts_match = (
            summary["events"] == report["source_events"]+report["boundary_events"]
            and summary["evaluations"] == report["symbol_evaluations"]
            and report["boundary_events"] == (bounds[1]-bounds[0])//OHLCV_INTERVAL
        )
        result = "FAIL" if checks["readback_mismatches"] or same is False or not counts_match else (
            "INCOMPLETE" if numeric_missing or uncovered else "PASS")
        report.update(
            result=result,session_date=str(day),database=str(path),database_bytes=path.stat().st_size,
            summary=summary,**checks,counts_match=counts_match,
            suppressed_point_percent=round(100*summary["suppressed_points"]/summary["candidate_points"],4),
            uncovered_symbols=uncovered,targets_without_numeric_comparisons=numeric_missing,
            logical_generation_matches_comparison=same,all_rows_digest_verified=True,
            reference_policy=config["reference_policy"],publication_policy=config["publication_policy"],
            inputs_pinned_at_start=True,journal_and_plan_hashes_unchanged=True,
            seal_and_full_readback_seconds=round(seal_seconds,6),
            boundary_readback_seconds=round(readback_seconds,6),
            total_wall_seconds=round(perf_counter()-started,6),
            provider_calls=False,journal_writes=False,history_writes=False,
            derived_database_written=True,live_collection_impact_tested=False,
        )
        print(json.dumps(report,indent=2))
        return 0 if result == "PASS" else 1
    except Exception as error:
        print(json.dumps({"result":"ERROR","error_type":type(error).__name__,
                          "detail":str(error),"database":str(path) if path else None},indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
