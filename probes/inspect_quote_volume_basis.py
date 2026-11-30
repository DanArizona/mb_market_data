"""Read-only comparison of retained opening quotes, intraday counters and candles.

No credentials, provider calls, collector controls, or database writes. The
comparison is diagnostic: quote receipt/provider times bracket the completed
bar boundary but do not certify the exact trade-time scope of either counter.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.history_preparation import normalize_history_symbols
from mb_market_data.observation_overlay import ET, OHLCV_INTERVAL
from mb_market_data.overlay_live_ohlcv import LiveOHLCVReader
from mb_market_data.overlay_session_catalog import inspect_session

UTC = timezone.utc


def aware(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("Naive evidence timestamp")
    return result


def provider_time(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return datetime.fromtimestamp(value / 1000, UTC)
    return None


def show_time(value, day):
    if value is None:
        return "-"
    stamp = (aware(value) if isinstance(value, str) else value).astimezone(ET)
    return (stamp.strftime("%H:%M:%S.%f")[:12] if stamp.date() == day
            else stamp.isoformat(timespec="seconds"))


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value != int(value):
        return None
    return int(value)


def opening_quotes(root, plan, day):
    path = root / "output" / "daily_session" / str(day) / "selection" / "snapshot.json"
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (payload["session_date"] != str(day)
            or payload["opening_content_sha256"] != plan["opening_content_sha256"]):
        raise ValueError("Opening snapshot identity mismatch")
    out = {}
    for row in payload["rows"]:
        received = row.get("response_received_at_utc")
        if not (row.get("eligible_for_selection") and received
                and aware(received) < aware(plan["opens_at"])):
            continue
        q = row["quote"]
        quote = q.get("quote") or {}
        ext = q.get("extended") or {}
        reg = q.get("regular") or {}
        out[row["symbol"]] = {
            "receipt": received, "q": count(quote.get("totalVolume")),
            "e": count(ext.get("totalVolume")), "realtime": q.get("realtime"),
            "quote_time": provider_time(quote.get("quoteTime")),
            "trade_time": provider_time(quote.get("tradeTime")),
            "regular_trade_time": provider_time(reg.get("regularMarketTradeTime")),
        }
    return out


def journal_quotes(path, day, symbols):
    sql = """
        SELECT o.symbol, a.channel, a.acquisition_id, a.completed_at_utc,
               o.status, o.realtime, o.response_received_at_utc,
               o.quote_total_volume, o.extended_total_volume, o.quote_time_ms,
               o.quote_trade_time_ms, o.extended_trade_time_ms,
               o.regular_market_trade_time_ms, o.quote_security_status
        FROM quote_observation AS o JOIN quote_acquisition AS a
            ON a.acquisition_id=o.acquisition_id
        WHERE o.symbol=? AND a.session_date=?
        ORDER BY julianday(o.response_received_at_utc), a.acquisition_id
    """
    rows = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=2.0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        for symbol in symbols:
            rows[symbol] = [dict(row) for row in db.execute(sql, (symbol, str(day)))]
    return rows


def quote_text(row, day, boundary=None, candle_regular=None, candle_preopen=None):
    receipt = aware(row["response_received_at_utc"])
    q = count(row["quote_total_volume"])
    e = count(row["extended_total_volume"])
    parts = [
        "received=" + show_time(receipt, day), row["channel"],
        "Q=" + str(q), "E=" + str(e),
        "qt=" + show_time(provider_time(row["quote_time_ms"]), day),
        "trade=" + show_time(provider_time(row["quote_trade_time_ms"]), day),
        "regtrade=" + show_time(provider_time(row["regular_market_trade_time_ms"]), day),
        "exttrade=" + show_time(provider_time(row["extended_trade_time_ms"]), day),
        "status=" + str(row["quote_security_status"]),
    ]
    if boundary is not None:
        parts.insert(0, f"dt={(receipt-boundary).total_seconds():+.3f}s")
        parts += [
            "Q-R=" + str(q-candle_regular if q is not None else None),
            "Q-P-R=" + str(q-candle_preopen-candle_regular if q is not None else None),
            "Q-E-R=" + str(q-e-candle_regular if q is not None and e is not None else None),
        ]
    return " ".join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--session-date", type=date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    args = parser.parse_args(argv)
    root, day = args.market_data_root.resolve(), args.session_date
    symbols = normalize_history_symbols(args.symbols)
    if len(symbols) > 5:
        parser.error("Select at most five diagnostic symbols")
    session = inspect_session(root, day)
    plan = json.loads(Path(session.plan_path).read_text(encoding="utf-8"))
    start, stop = aware(plan["opens_at"]).astimezone(ET), aware(plan["closes_at"]).astimezone(ET)
    evidence_root = plan.get("overlay_ohlcv_evidence_root")
    if not evidence_root:
        raise ValueError("Plan does not specify OHLCV evidence root")
    reader = LiveOHLCVReader(evidence_root, session_date=day)
    cutoff = datetime.now(UTC) if datetime.now(ET).date() == day else datetime.combine(
        day, datetime.max.time(), ET).astimezone(UTC)
    caches, errors = {}, {}
    for symbol in symbols:
        try:
            caches[symbol] = reader.latest(symbol, now=cutoff)
        except (OSError, ValueError, RuntimeError) as error:
            errors[symbol] = str(error)
    pre = opening_quotes(root, plan, day)
    rows = journal_quotes(session.journal_path, day, symbols)
    print("QUOTE VOLUME BASIS DIAGNOSTIC (ET; read-only; no provider calls)")
    print("Q=quote.totalVolume E=extended.totalVolume P=reported same-date preopen candle sum R=regular candle sum")
    print("Q-R, Q-P-R, Q-E-R are diagnostic residuals, not established errors.")
    for symbol in symbols:
        print("\nSYMBOL", symbol)
        p = pre.get(symbol)
        if p is None:
            print("  OPENING_SELECTION: no eligible pre-open quote")
        else:
            print("  OPENING_SELECTION:",
                  "received=" + show_time(p["receipt"], day),
                  "Q=" + str(p["q"]), "E=" + str(p["e"]),
                  "realtime=" + str(p["realtime"]),
                  "qt=" + show_time(p["quote_time"], day),
                  "trade=" + show_time(p["trade_time"], day),
                  "regtrade=" + show_time(p["regular_trade_time"], day))
        outcomes = rows[symbol]
        valid = [r for r in outcomes if r["status"] == "quote" and r["realtime"] == 1
                 and r["response_received_at_utc"] and count(r["quote_total_volume"]) is not None]
        times = [aware(r["response_received_at_utc"]) for r in valid]
        declines = sum(b["quote_total_volume"] < a["quote_total_volume"]
                       for a, b in zip(valid, valid[1:]))
        print("  JOURNAL:", dict(Counter(r["status"] for r in outcomes)),
              "valid_realtime_Q=", len(valid), "Q_decreases=", declines,
              "channels=", dict(Counter(r["channel"] for r in valid)))
        if valid:
            print("  FIRST:", quote_text(valid[0], day))
            print("  LAST: ", quote_text(valid[-1], day))
        cache = caches.get(symbol)
        if cache is None:
            print("  CANDLES:", errors.get(symbol, "no saved validated OHLCV bundle"))
            continue
        supported = min(stop, cache.request_end_et, cache.acquired_at_utc.astimezone(ET))
        bars = cache.candles
        pvol = sum(b.volume for b in bars if b.end_et <= start)
        pcount = sum(b.end_et <= start for b in bars)
        regular = [b for b in bars if start <= b.start_et and b.end_et <= supported]
        print("  CANDLES:", "received=" + show_time(cache.acquired_at_utc, day),
              "request_start=" + show_time(cache.request_start_et, day),
              "request_end=" + show_time(cache.request_end_et, day),
              "P=", pvol, "preopen_bars=", pcount, "regular_bars=", len(regular))
        n = max(0, (supported-start)//OHLCV_INTERVAL)
        boundaries = [start + i*OHLCV_INTERVAL for i in range(1, n+1)]
        # First two, midpoint, latest completed boundary; avoid huge transcripts.
        chosen = sorted(set(boundaries[:2] + boundaries[len(boundaries)//2:len(boundaries)//2+1]
                            + boundaries[-1:]))
        for boundary in chosen:
            rvol = sum(b.volume for b in regular if b.end_et <= boundary)
            print("  BOUNDARY", show_time(boundary, day), "R=", rvol,
                  "bars=", sum(b.end_et <= boundary for b in regular))
            before = [(t, row) for t, row in zip(times, valid) if t < boundary]
            after = [(t, row) for t, row in zip(times, valid) if t >= boundary]
            for label, candidates, index in (("BEFORE", before, -1), ("AFTER", after, 0)):
                if not candidates or abs((candidates[index][0]-boundary).total_seconds()) > 40:
                    print("   ", label, "no realtime quote within 40 seconds")
                    continue
                print("   ", label, quote_text(candidates[index][1], day, boundary, rvol, pvol))
    print("\nEND: No provider requests; no writes to journal or history.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
