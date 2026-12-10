"""Combined historical counter-order and saved polling-alert diagnostic."""
from __future__ import annotations

import argparse
from collections import Counter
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
from mb_market_data.quote_daily_coverage import read_counter_rows
from mb_market_data.quote_counter_decrease_diagnostic import analyze_pairs, read_alert_history


def rates(stats):
    result = {"pairs": stats["pairs"]}
    for key in sorted(stats):
        if key.endswith("_known"):
            name = key[:-6]
            known = stats[key]
            yes = stats[name + "_yes"]
            result[name] = {"yes": yes, "known": known,
                            "percent": round(100*yes/known, 4) if known else None}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--target-session", type=date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    args = parser.parse_args(argv)
    symbols = normalize_history_symbols(args.symbols)
    if len(symbols) > 5:
        parser.error("Select at most five diagnostic symbols")
    calendar = load_history_calendar(args.target_session)
    if any(spec.closes_at > datetime.now(timezone.utc) for spec in calendar.prior_sessions):
        parser.error("All prior sessions must already have closed")
    accepted, rejected, log_status, cases = [], {}, {}, []
    observations, decreases, others, channel_pairs = Counter(), Counter(), Counter(), Counter()
    per_symbol = {symbol: Counter() for symbol in symbols}
    for spec in calendar.prior_sessions:
        day = str(spec.day)
        try:
            session = inspect_session(args.market_data_root, spec.day)
            bounds = load_indicator_session_bounds(session.journal_path, spec.day)
            if bounds != (spec.opens_at, spec.closes_at):
                raise ValueError("Saved plan boundaries do not match history calendar")
            if session.controller_phase_saved != "FINISHED":
                raise ValueError("Saved controller phase is not FINISHED")
            rows = read_counter_rows(session.journal_path, spec.day, symbols)
            history = read_alert_history(Path(session.plan_path).parent / "health" / "alerts.jsonl")
            daily = {symbol: analyze_pairs(rows[symbol], *bounds, history) for symbol in symbols}
        except (OSError, ValueError, sqlite3.Error) as error:
            rejected[day] = str(error)
            continue
        accepted.append(day)
        log_status[day] = {"status": history.status, "records": len(history.changes),
                           "error": history.error}
        for symbol, report in daily.items():
            observations[symbol] += report["valid_observations"]
            per_symbol[symbol]["decreases"] += report["decreasing"]["pairs"]
            per_symbol[symbol]["other_pairs"] += report["other"]["pairs"]
            decreases.update(report["decreasing"])
            others.update(report["other"])
            channel_pairs.update(report["decreasing_channel_pairs"])
            for case in report["drops"]:
                cases.append(dict(session=day, symbol=symbol, alert_log_status=history.status, **case))
    summary = {
        "target_session": str(args.target_session), "calendar": calendar.calendar_version,
        "expected_prior_sessions": len(calendar.prior_sessions),
        "accepted_finished_journals": len(accepted), "rejected_dates": rejected,
        "valid_observations_by_symbol": dict(observations),
        "pairs_by_symbol": {s: dict(v) for s, v in per_symbol.items()},
        "decreasing_pairs": rates(decreases), "nondecreasing_pairs": rates(others),
        "decreasing_channel_pairs": dict(channel_pairs),
        "alert_logs_by_date": log_status,
        "notes": [
            "Receipt order and valid-observation gate match the previous coverage diagnostic.",
            "Alert context is the last logged relevant urgent state and transitions within +/-120 seconds of the later receipt. General monitor/journal/process conditions and either paired channel are relevant. No claim about individual popup displays or causal attribution.",
            "Missing, empty, or unreadable alert histories yield unknown associations. Only the three nearest relevant transitions are shown per decrease, along with the total nearby count.",
            "Known denominators are feature-specific. Provider trade or quote time need not be the counter's as-of time. Overlap alone does not establish stale information.",
        ],
        "provider_requests": 0, "journal_or_history_writes": False,
    }
    print("SUMMARY")
    print(json.dumps(summary, indent=2))
    print("DECREASING_PAIRS_JSONL (one line per pair; timestamps UTC)")
    for case in cases:
        print(json.dumps(case, separators=(",", ":")))
    print("END decreasing_pairs=", len(cases))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
