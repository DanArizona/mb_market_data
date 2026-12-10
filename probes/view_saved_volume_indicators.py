"""Open the unified Overlay with an existing daily journal and saved candles.

This convenience launcher only reads existing evidence. It makes no provider
request, starts no collector, and does not need an open market or a password.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "probes")]

from mb_market_data.indicator_session import load_indicator_session_bounds
from mb_market_data.observation_overlay import ET
from mb_market_data.overlay_live_ohlcv import BUNDLE_CACHE, LiveOHLCVReader
from mb_market_data.overlay_session_catalog import inspect_session


def saved_viewer_arguments(plan_file: Path, symbol: str, port: int) -> list[str]:
    """Resolve the exact session and newest raw-validated selected-symbol cache."""
    plan_file = plan_file.expanduser().resolve()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ValueError("Daily plan must be a JSON object")
    day = date.fromisoformat(plan["session_date"])
    selected = symbol.strip().upper()
    session = inspect_session(plan["data_root"], day)
    if Path(session.plan_path).resolve() != plan_file:
        raise ValueError("Supplied plan is not the matched daily-session plan")
    if load_indicator_session_bounds(session.journal_path, day) is None:
        raise ValueError("The matched plan has no valid opening/closing schedule")
    evidence_root = plan.get("overlay_ohlcv_evidence_root")
    if not isinstance(evidence_root, str) or not evidence_root.strip():
        raise ValueError("This plan does not name a saved OHLCV evidence folder")
    source = LiveOHLCVReader(evidence_root, session_date=day)
    # This is a historical read of an immutable bundle. The explicit cutoff
    # permits saved same-day receipts without pretending the session is live.
    cache = source.latest(selected, now=datetime.combine(day, time.max, ET))
    if cache is None:
        raise ValueError(f"No saved five-minute candles for {selected} on {day}; no request was made")
    bundle = (
        source.root / str(day) / selected
        / (cache.acquired_at_utc.strftime("%Y%m%dT%H%M%S%fZ") + "-" + cache.source_payload_sha256[:16])
    )
    arguments = [
        session.journal_path,
        "--observation-overlay-cache", str(bundle / BUNDLE_CACHE),
        "--overlay-symbol", selected,
        "--port", str(port),
    ]
    if session.nasdaq_events_path:
        arguments.extend(["--nasdaq-daily-events-json", session.nasdaq_events_path])
    return arguments


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file", required=True, type=Path)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--port", type=int, default=8054)
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("Use a local port between 1024 and 65535")
    try:
        arguments = saved_viewer_arguments(args.plan_file, args.symbol, args.port)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Saved indicator viewer: {error}")
        return 2
    print("Saved session · historical completed-bar model")
    print("Select the Indicators tab to inspect regular-session volume and share turnover.")
    print("The initial symbol uses its newest saved candle bundle; start this command with another --symbol to load another bundle.")
    from dashboard_quote_observation_journal import main as dashboard_main
    return dashboard_main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
