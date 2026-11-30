"""Compare saved regular-session 5-minute sums with Schwab daily bars.

Diagnostic only. Explicitly requested, bounded daily-history calls. Raw
responses and comparison results are saved separately; no history catalog,
indicator definition, quote journal or membership record is modified.
A match corroborates a day's volume sum, not exact intraday distribution.
A mismatch does not by itself establish why the two endpoints differ.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, timezone
import getpass
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time as clock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.history_stats import HistoryStore, _request
from mb_market_data.history_preparation import normalize_history_symbols
from mb_market_data.observation_overlay import ET
from mb_market_data.observation_overlay_acquisition import (
    _epoch_ms_to_et, _read_response_payload, _response_status, _volume,
)
from prepare_volume_history import resolve_ecfg

UTC = timezone.utc


def retained_rows(store, target, symbols):
    results = {}
    with closing(sqlite3.connect(store.database_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        for symbol in symbols:
            row = db.execute(
                "SELECT payload_json FROM baselines WHERE symbol=? AND target_session=? "
                "AND lookback_sessions=30 ORDER BY id DESC LIMIT 1",
                (symbol, str(target)),
            ).fetchone()
            if row is None:
                raise ValueError(f"No stored baseline request for {symbol} on {target}")
            req = _request(json.loads(row[0])["request"])
            if req.symbol != symbol or req.target.day != target:
                raise ValueError("Stored request identity mismatch")
            sources, fingerprint, ids = store._sources(db, req)
            days = []
            for session in req.prior_sessions:
                source = sources[session.day]
                bars = [] if source is None else [
                    bar for start, bar in source.items()
                    if session.opens_at <= start < session.closes_at
                ]
                days.append({
                    "date": str(session.day),
                    "source_available": source is not None,
                    "five_minute_bars": len(bars),
                    "five_minute_volume": None if source is None else sum(b.volume for b in bars),
                    "expected_five_minute_bars": int((session.closes_at - session.opens_at).total_seconds() // 300),
                })
            results[symbol] = (days, fingerprint, ids)
    return results


def compare_daily(payload, symbol, days):
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("Daily response symbol mismatch")
    candles = payload.get("candles")
    if not isinstance(candles, list):
        raise ValueError("Daily response has no candle list")
    daily = {}
    for bar in candles:
        if not isinstance(bar, dict):
            raise ValueError("Daily candle is not an object")
        stamp = _epoch_ms_to_et(bar.get("datetime"))
        day = str(stamp.date())
        if day in daily:
            raise ValueError(f"Multiple daily candles map to {day} ET")
        daily[day] = (_volume(bar), stamp.isoformat())
    out = []
    for item in days:
        row = dict(item)
        ref = daily.get(row["date"])
        v = row["five_minute_volume"]
        d = None if ref is None else ref[0]
        row.update(daily_volume=d, daily_timestamp_et=None if ref is None else ref[1],
                   daily_minus_intraday=None if d is None or v is None else d-v)
        if v is None:
            kind = "no_intraday_source"
        elif d is None:
            kind = "no_daily_bar_empty_intraday" if not row["five_minute_bars"] else "no_daily_bar_with_intraday"
        elif d == v:
            kind = "equal_positive" if d > 0 else "equal_zero"
        elif d > v:
            kind = "daily_greater"
        else:
            kind = "daily_less"
        row["comparison"] = kind
        out.append(row)
    return out, sorted(set(daily) - {row["date"] for row in days})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--target-session", required=True, type=date.fromisoformat)
    parser.add_argument("--symbols", required=True, nargs="+")
    parser.add_argument("--ecfg", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        symbols = normalize_history_symbols(args.symbols)
        if len(symbols) > 5:
            raise ValueError("Diagnostic permits at most five symbols per run")
        store = HistoryStore(args.market_data_root)
        retained = retained_rows(store, args.target_session, symbols)
        if any(date.fromisoformat(day["date"]) >= datetime.now(ET).date()
               for days, _, _ in retained.values() for day in days):
            raise ValueError("Use only prior completed session dates for this diagnostic")
        ecfg = resolve_ecfg(args.ecfg)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as error:
        print(f"LOCAL INPUT ERROR: {error}")
        return 2
    folder = store.root / "diagnostics" / "daily_volume_reconciliation" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)
    from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
    try:
        client = make_secure_schwab_client(
            ecfg, getpass.getpass("Encrypted config password: "),
            timeout=30, call_on_auth=console_auth_callback,
        )
    except Exception as error:
        print(f"AUTHENTICATION ERROR: {type(error).__name__}")
        return 2
    attempts = 0
    report = []
    try:
        for symbol in symbols:
            days, fingerprint, ids = retained[symbol]
            params = {
                "periodType": "year", "frequencyType": "daily", "frequency": 1,
                "startDate": datetime.combine(date.fromisoformat(days[0]["date"]), time.min, ET),
                "endDate": datetime.combine(date.fromisoformat(days[-1]["date"]), time.max, ET),
                "needExtendedHoursData": False, "needPreviousClose": False,
            }
            entry = {"symbol": symbol, "intraday_source_fingerprint": fingerprint,
                     "intraday_source_ids": list(ids),
                     "parameters": {k: v.isoformat() if isinstance(v, datetime) else v
                                    for k, v in params.items()}}
            report.append(entry)
            try:
                if attempts:
                    clock.sleep(1.0)
                attempts += 1
                entry["request_started_at_utc"] = datetime.now(UTC).isoformat()
                response = client.price_history(symbol, **params)
                entry["response_received_at_utc"] = datetime.now(UTC).isoformat()
                entry["http_status"] = _response_status(response)
                if not bool(getattr(response, "ok", False)):
                    entry["error"] = f"HTTP {entry['http_status']}"
                    continue
                payload, raw = _read_response_payload(response)
                (folder / f"{symbol}_daily_response.json").write_bytes(raw)
                entry["daily_raw_sha256"] = hashlib.sha256(raw).hexdigest()
                rows, extra_days = compare_daily(payload, symbol, days)
                entry.update(rows=rows, extra_daily_dates=extra_days,
                             summary=dict(Counter(r["comparison"] for r in rows)))
            except Exception as error:
                # Do not echo SDK exceptions that might contain request details.
                entry["error"] = type(error).__name__
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as error:
                print(f"CLIENT CLEANUP WARNING: {type(error).__name__}")
    result = {"target_session": str(args.target_session), "application_attempts": attempts,
              "sdk_transport_attempts": "not_measured",
              "daily_date_mapping": "provider timestamp converted to America/New_York",
              "rows": report}
    (folder / "report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("DAILY VOLUME RECONCILIATION (diagnostic; no indicator changes)")
    for row in report:
        print(row["symbol"], row.get("summary", row.get("error")),
              "extra_daily_dates=", row.get("extra_daily_dates", []))
        for kind in ("daily_greater", "daily_less", "no_daily_bar_with_intraday"):
            examples = [r for r in row.get("rows", []) if r["comparison"] == kind]
            if kind == "daily_greater":
                examples = [r for r in examples if r["five_minute_bars"] == 0] or examples
            if examples:
                r = examples[0]
                print(" ", kind, r["date"], "bars=", r["five_minute_bars"],
                      "5m_sum=", r["five_minute_volume"], "daily=", r["daily_volume"])
    print("APPLICATION_ATTEMPTS:", attempts)
    print("REPORT:", folder / "report.json")
    return 2 if any("error" in row for row in report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
