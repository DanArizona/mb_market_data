"""Inspect prior-session quote-counter endpoint coverage; no live requests or writes."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.history_preparation import load_history_calendar, normalize_history_symbols
from mb_market_data.indicator_session import load_indicator_session_bounds
from mb_market_data.overlay_session_catalog import inspect_session
from mb_market_data.quote_daily_coverage import read_counter_rows, summarize_counter_rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--target-session", type=date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    args = parser.parse_args(argv)
    root = args.market_data_root.resolve()
    symbols = normalize_history_symbols(args.symbols)
    if len(symbols) > 5:
        parser.error("Select at most five diagnostic symbols")
    calendar = load_history_calendar(args.target_session)
    if any(spec.closes_at > datetime.now(timezone.utc) for spec in calendar.prior_sessions):
        parser.error("All prior sessions must already have closed")
    results = {symbol: {} for symbol in symbols}
    rejected = {}
    accepted = []
    for spec in calendar.prior_sessions:
        day = str(spec.day)
        try:
            session = inspect_session(root, spec.day)
            bounds = load_indicator_session_bounds(session.journal_path, spec.day)
            if bounds != (spec.opens_at, spec.closes_at):
                raise ValueError("Saved plan boundaries do not match history calendar")
            if session.controller_phase_saved != "FINISHED":
                raise ValueError("Saved controller phase is not FINISHED")
            rows = read_counter_rows(session.journal_path, spec.day, symbols)
            daily = {symbol: summarize_counter_rows(rows[symbol], *bounds) for symbol in symbols}
        except (OSError, ValueError, sqlite3.Error) as error:
            rejected[day] = str(error)
            continue
        accepted.append(day)
        for symbol in symbols:
            results[symbol][day] = daily[symbol]
    summary = {}
    for symbol, days in results.items():
        summary[symbol] = {
            "sessions_with_valid_counter": sum(r["samples"] > 0 for r in days.values()),
            "sessions_with_provisional_opening": sum(r["provisional_opening"] for r in days.values()),
            "clean_endpoints_within_5s": sum(r["clean_5s_endpoints"] for r in days.values()),
            "clean_endpoints_within_35s": sum(r["clean_35s_endpoints"] for r in days.values()),
            "provisional_open_and_clean_5s_endpoints": sum(
                r["provisional_opening"] and r["clean_5s_endpoints"] for r in days.values()),
            "sessions_with_decrease_or_conflict": sum(
                bool(r["decreases"] or r["conflicts"]) for r in days.values()),
            "5s_provisional_candidate_dates": [
                day for day, r in days.items()
                if r["provisional_opening"] and r["clean_5s_endpoints"]
            ],
        }
    print(json.dumps({
        "target_session": str(args.target_session),
        "calendar": calendar.calendar_version,
        "expected_prior_sessions": len(calendar.prior_sessions),
        "first_prior_session": str(calendar.prior_sessions[0].day),
        "last_prior_session": str(calendar.prior_sessions[-1].day),
        "accepted_finished_journals": len(accepted),
        "rejected_dates": rejected,
        "symbols": summary,
        "note": "Endpoint candidates only; no daily median or exact trade inclusion established. "
                "Only this data root and prior closed sessions were examined.",
        "provider_requests": 0,
        "journal_or_history_writes": False,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
