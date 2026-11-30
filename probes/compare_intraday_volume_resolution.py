"""Compare retained 5-minute history with a new 1-minute response.

A bounded diagnostic, not a change to the historical completeness policy.
Only prior completed regular sessions; the history catalog is read-only.
Raw one-minute responses and comparisons are saved in history/diagnostics.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import getpass
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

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
MINUTE = timedelta(minutes=1)
FIVE = timedelta(minutes=5)


def retained_inputs(store, target, day, symbols):
    result = {}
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
                raise ValueError(f"No retained request for {symbol} on {target}")
            req = _request(json.loads(row[0])["request"])
            if req.symbol != symbol or req.target.day != target:
                raise ValueError("Stored request identity mismatch")
            session = next((s for s in req.prior_sessions if s.day == day), None)
            if session is None or session.closes_at >= datetime.now(UTC):
                raise ValueError("Comparison requires a completed session in the retained request")
            sources, fingerprint, ids = store._sources(db, req)
            if sources[day] is None:
                raise ValueError(f"No validated retained source for {symbol} on {day}")
            five = {t: b.volume for t, b in sources[day].items()
                    if session.opens_at <= t < session.closes_at}
            result[symbol] = (session, five, fingerprint, ids)
    return result


def compare(payload, symbol, session, five):
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("One-minute response symbol mismatch")
    candles = payload.get("candles")
    if not isinstance(candles, list):
        raise ValueError("One-minute response has no candle list")
    one = {}
    extra = 0
    previous = None
    for item in candles:
        if not isinstance(item, dict):
            raise ValueError("Invalid candle object")
        stamp = _epoch_ms_to_et(item.get("datetime"))
        if previous is not None and stamp <= previous:
            raise ValueError("Duplicate or out-of-order timestamps")
        previous = stamp
        if not session.opens_at <= stamp < session.closes_at:
            extra += 1
            continue
        if stamp.second or stamp.microsecond or stamp + MINUTE > session.closes_at:
            raise ValueError("Misaligned one-minute candle")
        one[stamp] = _volume(item)
    rows = []
    start = session.opens_at
    while start < session.closes_at:
        minutes = [one[start + i * MINUTE] for i in range(5)
                   if start + i * MINUTE in one]
        v5 = five.get(start)
        v1 = sum(minutes) if minutes else None
        if v5 is None:
            category = ("both_absent" if v1 is None else
                        "missing_5m_positive_1m" if v1 > 0 else "missing_5m_zero_1m")
        elif v1 is None:
            category = "present_5m_absent_1m"
        elif v1 == v5:
            category = "present_equal"
        else:
            category = "present_different"
        rows.append({"start_et": start.isoformat(), "five_minute_volume": v5,
                     "one_minute_bars": len(minutes), "one_minute_sum": v1,
                     "comparison": category})
        start += FIVE
    return {
        "expected_five_minute_intervals": len(rows),
        "returned_five_minute_bars": len(five),
        "returned_one_minute_regular_bars": len(one),
        "excluded_one_minute_bars": extra,
        "five_minute_sum": sum(five.values()),
        "one_minute_sum": sum(one.values()),
        "summary": dict(Counter(row["comparison"] for row in rows)),
        "intervals": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--target-session", type=date.fromisoformat, required=True)
    parser.add_argument("--compare-session", type=date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--ecfg", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        symbols = normalize_history_symbols(args.symbols)
        if len(symbols) > 3:
            raise ValueError("Diagnostic permits at most three symbols")
        store = HistoryStore(args.market_data_root)
        saved = retained_inputs(store, args.target_session, args.compare_session, symbols)
        ecfg = resolve_ecfg(args.ecfg)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as error:
        print(f"LOCAL INPUT ERROR: {error}")
        return 2
    folder = (store.root / "diagnostics" / "intraday_volume_resolution"
              / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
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
    attempts, report = 0, []
    try:
        for symbol in symbols:
            session, five, fingerprint, ids = saved[symbol]
            params = {
                "periodType": "day", "frequencyType": "minute", "frequency": 1,
                "startDate": session.opens_at, "endDate": session.closes_at,
                "needExtendedHoursData": False, "needPreviousClose": False,
            }
            entry = {"symbol": symbol, "intraday_source_fingerprint": fingerprint,
                     "intraday_source_ids": list(ids),
                     "parameters": {k: v.isoformat() if isinstance(v, datetime) else v
                                    for k, v in params.items()}}
            report.append(entry)
            try:
                if attempts:
                    time.sleep(1)
                attempts += 1
                entry["request_started_at_utc"] = datetime.now(UTC).isoformat()
                response = client.price_history(symbol, **params)
                entry["response_received_at_utc"] = datetime.now(UTC).isoformat()
                entry["http_status"] = _response_status(response)
                if not bool(getattr(response, "ok", False)):
                    entry["error"] = f"HTTP {entry['http_status']}"
                    continue
                payload, raw = _read_response_payload(response)
                (folder / f"{symbol}_1m_response.json").write_bytes(raw)
                entry["raw_sha256"] = hashlib.sha256(raw).hexdigest()
                entry.update(compare(payload, symbol, session, five))
            except Exception as error:
                entry["error"] = type(error).__name__
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as error:
                print(f"CLIENT CLEANUP WARNING: {type(error).__name__}")
    result = {"target_session": str(args.target_session),
              "compare_session": str(args.compare_session),
              "application_attempts": attempts, "sdk_transport_attempts": "not_measured",
              "rows": report}
    (folder / "report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("INTRADAY VOLUME RESOLUTION (diagnostic; no indicator changes)")
    for row in report:
        if "error" in row:
            print(row["symbol"], row["error"])
            continue
        print(row["symbol"], "5m_bars=", row["returned_five_minute_bars"],
              "expected=", row["expected_five_minute_intervals"],
              "1m_bars=", row["returned_one_minute_regular_bars"],
              "5m_sum=", row["five_minute_sum"], "1m_sum=", row["one_minute_sum"])
        print(" ", row["summary"])
        for interval in [i for i in row["intervals"] if i["comparison"] in
                         ("missing_5m_positive_1m", "present_different", "present_5m_absent_1m")][:3]:
            print(" ", interval)
        if row["symbol"] == "ZYN":
            for interval in row["intervals"]:
                if interval["start_et"][11:16] == "12:05":
                    print("  KNOWN_HALT_INTERVAL:", interval)
    print("APPLICATION_ATTEMPTS:", attempts)
    print("REPORT:", folder / "report.json")
    return 2 if any("error" in row for row in report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
