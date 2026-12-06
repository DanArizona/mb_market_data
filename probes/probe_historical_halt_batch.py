"""Screen and compare up to five historical halt symbols using one saved Nasdaq feed.

Default: local read-only screening. Explicit --fetch-minute: one authenticated
client, one password prompt, one application-level request per missing symbol.
Existing GOVX evidence and production data are never overwritten.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import getpass
import json
from pathlib import Path
import re
import sys
import time

from probe_historical_halt_anchor import (
    ROOT, ET, UTC, dump, bundle_write, read_bundle, minute_bars, quote_rows,
    q_sample, halt_report, history_inventory, load_indicator_session_bounds,
    load_daily_nasdaq_halt_events, load_overlay_halt_intervals, inspect_session,
    _read_response_payload,
)

DEFAULT_SYMBOLS = ("GSIW", "AGXI", "NTHI", "JAGX", "NCI")


def normalize_symbols(values):
    symbols = tuple(value.strip().upper() for value in values)
    if (not 1 <= len(symbols) <= 5 or len(set(symbols)) != len(symbols)
            or any(not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,19}", s) or ".." in s for s in symbols)):
        raise ValueError("Supply one to five distinct exact symbols")
    return symbols


def shared_nasdaq(folder, day):
    """GOVX's original acquisition contains the entire dated Nasdaq feed."""
    folder = Path(folder).resolve()
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    origin = normalize_symbols([manifest["symbol"]])[0]
    meta, files = read_bundle(folder, "nasdaq-historical-v1", origin, day,
                              ("raw.xml", "normalized.json"))
    records = json.loads(files["normalized.json"])
    if not isinstance(records, list) or len(records) != meta["records"]:
        raise ValueError("Saved Nasdaq feed record count mismatch")
    return folder / "normalized.json", len(records), origin


def read_minutes(folder, symbol, day, start, stop):
    if not folder.exists():
        return None, None
    meta, files = read_bundle(folder, "schwab-price-history-1m-v1", symbol, day,
                             ("price_history_raw.json",))
    if (meta.get("frequency_minutes_requested") != 1 or
            meta.get("request_start_et") != start.isoformat() or
            meta.get("request_end_et") != stop.isoformat() or
            meta.get("extended_hours") is not True):
        raise ValueError("Saved minute request parameters mismatch")
    return minute_bars(json.loads(files["price_history_raw.json"]), symbol, start, stop)


def compare_symbol(symbol, historical, daily, quotes, bars, extra, opens, closes):
    history_by_start = {h.start_et: h for h in historical}
    daily_by_start = {h.start_et: h for h in daily}
    rows = []
    for h in historical:
        if not opens <= h.start_et < closes:
            continue
        # The actual start of a prior recorded halt and the retrospective
        # report are distinct facts; keep the receipt metadata separate.
        row = halt_report(h, bars or {}, quotes, closes)
        if bars is None:
            row["one_minute"] = None
        observed = daily_by_start.get(h.start_et)
        row["nasdaq_first_received_et"] = (
            observed.first_observed_at_utc.astimezone(ET).isoformat()
            if observed is not None and observed.first_observed_at_utc else None)
        row["saved_daily_reported_resumption_et"] = (
            observed.end_et.isoformat() if observed is not None and observed.end_et else None)
        rows.append(row)

    with_quotes = [r for r in rows if r["quotes_during_halt"]]
    flat_quotes = [r for r in with_quotes if len(r["distinct_in_halt_quote_prices"]) == 1]
    summary = {
        "symbol": symbol,
        "regular_session_halts": len(rows),
        "daily_nasdaq_episodes": len(daily),
        "historical_nasdaq_episodes": len(historical),
        "starts_only_in_daily": sorted(t.isoformat() for t in daily_by_start.keys() - history_by_start.keys()),
        "starts_only_in_retrospective": sorted(t.isoformat() for t in history_by_start.keys() - daily_by_start.keys()),
        "resumption_disagreements": sorted(
            t.isoformat() for t in history_by_start.keys() & daily_by_start.keys()
            if history_by_start[t].end_et != daily_by_start[t].end_et),
        "valid_realtime_quote_count": len(quotes),
        "first_valid_quote": q_sample(quotes[0] if quotes else None),
        "last_valid_quote": q_sample(quotes[-1] if quotes else None),
        "halts_with_quotes": len(with_quotes),
        "halts_without_quotes": len(rows) - len(with_quotes),
        "halts_with_constant_quote_price": len(flat_quotes),
        "halts_with_multiple_quote_prices": len(with_quotes) - len(flat_quotes),
        "in_halt_quote_count": sum(r["quotes_during_halt"] for r in rows),
        "minute_evidence": "not acquired" if bars is None else ("empty" if not bars else "retained"),
    }
    if bars is not None:
        regular = [bar for t, bar in bars.items() if opens <= t < closes]
        candidates = [r for r in rows if r["one_minute"]["candidate_price"] is not None]
        start_minute = [r for r in candidates
                        if r["one_minute"]["candidate_kind"].startswith("halt-start-minute")]
        comparable = [r for r in start_minute if r["quotes_during_halt"]]
        matched = [r for r in comparable if r["one_minute"]["candidate_matches_all_in_halt_quotes"] is True]
        summary.update({
            "regular_minute_bars": len(regular),
            "regular_volume_as_returned": sum(bar["volume"] for bar in regular),
            "regular_zero_volume_bars": sum(bar["volume"] == 0 for bar in regular),
            "regular_missing_minutes": int((closes-opens).total_seconds()/60) - len(regular),
            "response_bars_outside_requested_interval": extra,
            "halts_with_candidate": len(candidates),
            "halts_with_start_minute_candidate": len(start_minute),
            "halts_with_preceding_minute_fallback": len(candidates) - len(start_minute),
            "start_minute_comparable_halts": len(comparable),
            "start_minute_matched_all_quotes": len(matched),
            "start_minute_mismatch_halts": [r["halt_start_et"] for r in comparable if r not in matched],
            "start_minute_quotes_corroborating": sum(r["quotes_during_halt"] for r in matched),
            "halts_with_midpoint_bar": sum(r["one_minute"]["midpoint_minute"] is not None for r in rows),
            "fully_inside_minutes_per_episode": sum(r["one_minute"]["fully_inside_minutes"] for r in rows),
            "missing_inside_minutes_per_episode": sum(len(r["one_minute"]["missing_fully_inside_minutes"]) for r in rows),
            "positive_volume_inside_minutes_per_episode": sum(len(r["one_minute"]["positive_volume_inside"]) for r in rows),
        })
    return summary, rows


def request_minute(client, folder, symbol, day, start, stop):
    """One application request, preserve original bytes, no retry."""
    if folder.exists():
        raise FileExistsError("Existing minute bundle must not be overwritten")
    sent = datetime.now(UTC)
    response = client.price_history(
        symbol, frequencyType="minute", frequency=1, periodType="day",
        startDate=start, endDate=stop, needExtendedHoursData=True, needPreviousClose=False,
    )
    received = datetime.now(UTC)
    if not response.ok:
        return {"symbol": symbol, "status": "http_error", "http_status": response.status_code}
    _, raw = _read_response_payload(response)
    bundle_write(folder, {"price_history_raw.json": raw}, {
        "kind": "schwab-price-history-1m-v1", "symbol": symbol, "session_date": str(day),
        "frequency_minutes_requested": 1, "request_start_et": start.isoformat(),
        "request_end_et": stop.isoformat(), "request_started_utc": sent.isoformat(),
        "response_received_utc": received.isoformat(), "http_status": response.status_code,
        "application_price_history_attempts": 1, "extended_hours": True,
    })
    return {"symbol": symbol, "status": "saved", "http_status": response.status_code}


def fetch_missing(client, pending, day, start, stop, *, pause=time.sleep):
    """Explicitly bounded batch; never repeat a request within this invocation."""
    outcomes = []
    for index, (symbol, folder) in enumerate(pending):
        if index:
            pause(1.0)
        print(f"Request {index+1}/{len(pending)}: {symbol}", file=sys.stderr, flush=True)
        try:
            outcome = request_minute(client, folder, symbol, day, start, stop)
        except Exception as error:
            # Stop on an ambiguous transport/persistence failure, preserving
            # earlier successful bundles and never echoing credential details.
            outcomes.append({"symbol": symbol, "status": "error", "error_type": type(error).__name__})
            break
        outcomes.append(outcome)
        if outcome["status"] != "saved" and outcome.get("http_status") != 404:
            break
    return outcomes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--session-date", type=date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    parser.add_argument("--nasdaq-bundle", type=Path)
    parser.add_argument("--fetch-minute", action="store_true")
    parser.add_argument("--ecfg")
    parser.add_argument("--details", action="store_true", help="Include all per-halt evidence in JSON")
    args = parser.parse_args(argv)

    symbols = normalize_symbols(args.symbols)
    day = args.session_date
    root = args.market_data_root.resolve()
    matched = inspect_session(root, day)
    journal = Path(matched.journal_path)
    bounds = load_indicator_session_bounds(journal, day)
    if bounds is None:
        raise ValueError("No identity-matched regular-session bounds")
    opens, closes = bounds
    if datetime.now(ET) <= closes or matched.controller_phase_saved not in ("FINISHED", "FINISHED_WITH_FINDINGS"):
        raise ValueError("Use only a completed saved daily session")
    plan = json.loads(Path(matched.plan_path).read_text(encoding="utf-8"))
    request_start = opens.replace(hour=0, minute=0)
    experiment = (ROOT / "output" / "historical_halt_anchor").resolve()
    if experiment.is_relative_to(root) or root.is_relative_to(experiment):
        raise ValueError("Experiment output must be outside production data root")
    nasdaq = args.nasdaq_bundle or experiment / f"{day}-GOVX" / "nasdaq"
    normalized, record_count, origin = shared_nasdaq(nasdaq, day)

    contexts = {}
    summaries = []
    pending = []
    for symbol in symbols:
        try:
            folder = (experiment / f"{day}-{symbol}" / "minute").resolve()
            if not folder.is_relative_to(experiment) or folder.is_relative_to(root):
                raise ValueError("Unsafe experiment evidence path")
            historical = load_overlay_halt_intervals(normalized, symbol=symbol, session_date=day)
            daily = (load_daily_nasdaq_halt_events(Path(matched.nasdaq_events_path), symbol=symbol, session_date=day)
                     if matched.nasdaq_events_path else ())
            quotes = quote_rows(journal, symbol, day)
            bars, extra = read_minutes(folder, symbol, day, request_start, closes)
            inventory = history_inventory(root, plan, day, symbol)
            summary, rows = compare_symbol(symbol, historical, daily, quotes, bars, extra, opens, closes)
            summary["existing_five_minute_inventory"] = inventory
            contexts[symbol] = (folder, historical, daily, quotes, inventory)
            if bars is None and rows:
                pending.append((symbol, folder))
            if args.details:
                summary["halts"] = rows
            summaries.append(summary)
        except Exception as error:
            summaries.append({"symbol": symbol, "screening_error": type(error).__name__})

    outcomes = []
    if args.fetch_minute and pending:
        from acquire_observation_overlay_ohlcv import resolve_ecfg
        from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
        print(f"Up to {len(pending)} application price_history requests; no application retry.",
              file=sys.stderr, flush=True)
        ecfg = resolve_ecfg(args.ecfg)
        password = getpass.getpass("Encrypted config password: ")
        client = None
        try:
            client = make_secure_schwab_client(ecfg, password, timeout=30, call_on_auth=console_auth_callback)
            password = None
            outcomes = fetch_missing(client, pending, day, request_start, closes)
        finally:
            password = None
            if client is not None:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
        # Re-read the immutable bundles rather than analyzing transient responses.
        for index, summary in enumerate(summaries):
            symbol = summary["symbol"]
            if symbol not in contexts:
                continue
            folder, historical, daily, quotes, inventory = contexts[symbol]
            try:
                bars, extra = read_minutes(folder, symbol, day, request_start, closes)
                updated, rows = compare_symbol(symbol, historical, daily, quotes, bars, extra, opens, closes)
                updated["existing_five_minute_inventory"] = inventory
                if args.details:
                    updated["halts"] = rows
                summaries[index] = updated
            except Exception as error:
                summaries[index] = dict(summary, minute_analysis_error=type(error).__name__)

    print(dump({
        "session_date": str(day),
        "nasdaq_source": str(normalized),
        "nasdaq_bundle_origin_symbol": origin,
        "nasdaq_feed_records": record_count,
        "new_nasdaq_requests": 0,
        "fetch_minute_enabled": args.fetch_minute,
        "eligible_missing_minute_symbols_before_acquisition": [symbol for symbol, _ in pending],
        "application_price_history_attempts": len(outcomes),
        "acquisition_outcomes": outcomes,
        "symbols": summaries,
        "journal_modified": False,
        "production_changes": False,
    }))
    errors = any("screening_error" in s or "minute_analysis_error" in s for s in summaries)
    incomplete = args.fetch_minute and (
        len(outcomes) != len(pending) or any(o["status"] != "saved" for o in outcomes))
    return 2 if errors or incomplete else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"Historical halt batch failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1)
