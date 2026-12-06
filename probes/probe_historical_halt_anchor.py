"""Isolated, explicit GOVX-style historical halt-price experiment.

Default is read-only inspection. --fetch-nasdaq and --fetch-minute are separate
opt-ins. No writes to polling journals, shared history, or existing caches.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import getpass
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as XML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.indicator_session import load_indicator_session_bounds
from mb_market_data.nasdaq_halts import fetch_trade_halts, normalize_nasdaq_xml
from mb_market_data.observation_overlay import ET
from mb_market_data.observation_overlay_acquisition import (
    _epoch_ms_to_et, _number, _read_response_payload, _volume,
)
from mb_market_data.overlay_halts import (
    load_daily_nasdaq_halt_events, load_overlay_halt_intervals,
)
from mb_market_data.overlay_session_catalog import inspect_session

UTC = timezone.utc
MINUTE = timedelta(minutes=1)


def dump(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, default=str)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def bundle_write(folder, files, metadata):
    """Publish a new evidence directory atomically; never overwrite evidence."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        raise FileExistsError(f"Retained bundle already exists: {folder}")
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=folder.parent) as tmp:
        staging = Path(tmp) / "bundle"
        staging.mkdir()
        for name, content in files.items():
            (staging / name).write_bytes(content)
        metadata = dict(metadata, sha256={name: sha(raw) for name, raw in files.items()})
        (staging / "manifest.json").write_text(dump(metadata) + "\n", encoding="utf-8")
        staging.rename(folder)


def read_bundle(folder, kind, symbol, day, names):
    metadata = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if (metadata.get("kind"), metadata.get("symbol"), metadata.get("session_date")) != (kind, symbol, str(day)):
        raise ValueError("Saved experiment bundle identity mismatch")
    result = {}
    for name in names:
        raw = (folder / name).read_bytes()
        if sha(raw) != metadata["sha256"][name]:
            raise ValueError("Saved experiment bundle hash mismatch")
        result[name] = raw
    return metadata, result


def minute_bars(payload, symbol, start, stop):
    """Retain only exact-day, aligned one-minute response rows; never fill gaps."""
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("Price history response symbol mismatch")
    if not isinstance(payload.get("candles"), list):
        raise ValueError("Missing candle array")
    bars = {}
    extra = 0
    for raw in payload["candles"]:
        when = _epoch_ms_to_et(raw.get("datetime"))
        if not start <= when < stop:
            extra += 1
            continue
        if when.second or when.microsecond or when in bars:
            raise ValueError("Unaligned or duplicate minute timestamp")
        o, h, l, c = [_number(raw, key) for key in ("open", "high", "low", "close")]
        v = _volume(raw)
        if min(o, h, l, c) <= 0 or not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid OHLC values")
        bars[when] = {"start_et": when.isoformat(), "open": o, "high": h,
                      "low": l, "close": c, "volume": v}
    return dict(sorted(bars.items())), extra


def quote_rows(journal, symbol, day):
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute("""
            SELECT a.completed_at_utc, a.channel, q.quote_last_price,
                   q.quote_security_status, q.realtime, q.quote_trade_time_ms
            FROM quote_observation q JOIN quote_acquisition a USING(acquisition_id)
            WHERE a.session_date=? AND q.symbol=? AND q.status='quote'
            ORDER BY a.completed_at_utc, a.channel
        """, (str(day), symbol)).fetchall()
    return [(datetime.fromisoformat(t).astimezone(ET), channel, price, status, trade_ms)
            for t, channel, price, status, realtime, trade_ms in rows
            if realtime == 1 and isinstance(price, (int, float))
            and math.isfinite(price) and price > 0]


def q_sample(q):
    if q is None:
        return None
    t, channel, price, status, trade_ms = q
    return {"available_et": t.isoformat(), "channel": channel, "price": price,
            "security_status": status,
            "trade_time_et": datetime.fromtimestamp(trade_ms / 1000, ET).isoformat()
            if trade_ms and trade_ms > 0 else None}


def halt_report(halt, bars, quotes, stop):
    start, end = halt.start_et, halt.end_et
    cutoff = min(end, stop) if end is not None else stop
    prior = [q for q in quotes if q[0] < start]
    within = [q for q in quotes if start <= q[0] < cutoff]
    # A halt-start bar is an estimate, not tick-level proof. Reject a bar
    # crossing the reported resumption; reject start-aligned bars as anchors.
    started_minute = start.replace(second=0, microsecond=0)
    containing = bars.get(started_minute)
    safe_start_bar = (
        containing if containing and containing["volume"] > 0
        and started_minute < start and end is not None
        and started_minute + MINUTE <= end and started_minute + MINUTE <= stop
        else None
    )
    previous = [(t, bar) for t, bar in bars.items()
                if t + MINUTE <= start and bar["volume"] > 0]
    prev_t, prev_bar = previous[-1] if previous else (None, None)
    full = []
    t = started_minute if started_minute >= start else started_minute + MINUTE
    while t + MINUTE <= cutoff:
        full.append(t)
        t += MINUTE
    inside = [bars[t] for t in full if t in bars]
    zero = [b for b in inside if b["volume"] == 0]
    positive = [b for b in inside if b["volume"] > 0]
    flat_zero = [b for b in zero if b["open"] == b["high"] == b["low"] == b["close"]]
    middle = ((start + (end - start) / 2).replace(second=0, microsecond=0)
              if end is not None else None)
    candidate = safe_start_bar or prev_bar
    prices = sorted({q[2] for q in within})
    return {
        "halt_start_et": start.isoformat(), "reported_trade_resumption_et": end.isoformat() if end else None,
        "reason": halt.reason_code,
        "nasdaq_first_received_et": halt.first_observed_at_utc.astimezone(ET).isoformat()
        if halt.first_observed_at_utc else None,
        "first_quote_during_halt": q_sample(within[0] if within else None),
        "last_quote_before_halt": q_sample(prior[-1] if prior else None),
        "quotes_during_halt": len(within), "distinct_in_halt_quote_prices": prices,
        "one_minute": None if bars is None else {
            "halt_start_minute": containing,
            "previous_positive_volume_minute": prev_bar,
            "previous_bar_age_seconds": (start - (prev_t + MINUTE)).total_seconds() if prev_t else None,
            "midpoint_minute_start_et": middle.isoformat() if middle else None,
            "midpoint_minute": bars.get(middle),
            "fully_inside_minutes": len(full),
            "missing_fully_inside_minutes": [t.isoformat() for t in full if t not in bars],
            "zero_volume_inside": zero,
            "flat_zero_volume_inside_count": len(flat_zero),
            "positive_volume_inside": positive,
            "candidate_kind": "halt-start-minute close (retrospective estimate)"
            if safe_start_bar else ("preceding positive-volume minute close (may be stale)" if prev_bar else None),
            "candidate_price": candidate["close"] if candidate else None,
            "candidate_matches_all_in_halt_quotes": (
                all(math.isclose(p, candidate["close"], rel_tol=1e-9, abs_tol=1e-6) for p in prices)
                if candidate and prices else None),
        },
    }


def history_inventory(root, plan, day, symbol):
    result = {"shared_history_sources": [], "saved_live_cache_bundles": []}
    dbpath = root / "history" / "reference_stats.sqlite3"
    if dbpath.is_file():
        with closing(sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            result["shared_history_sources"] = [
                {"volume_basis": basis, "acquired_at_utc": acquired,
                 "directory": str(root / "history" / relative)}
                for basis, acquired, relative in db.execute("""
                    SELECT h.volume_basis, h.acquired_at_utc, s.relative_directory
                    FROM history_sessions h JOIN sources s USING(source_id)
                    WHERE h.symbol=? AND h.session_date=?
                    ORDER BY h.acquired_at_utc
                """, (symbol, str(day)))
            ]
    evidence = plan.get("overlay_ohlcv_evidence_root")
    if isinstance(evidence, str) and evidence:
        folder = Path(evidence) / str(day) / symbol
        result["live_cache_directory"] = str(folder)
        if folder.is_dir():
            result["saved_live_cache_bundles"] = [
                str(p.parent) for p in sorted(folder.glob("*/ohlcv_cache.json"))
                if (p.parent / "price_history_raw.json").is_file()
            ]
    return result


def fetch_nasdaq_bundle(folder, symbol, day):
    if folder.exists():
        raise FileExistsError(f"Nasdaq bundle already exists: {folder}")
    feed = fetch_trade_halts(day)
    xml = XML.fromstring(normalize_nasdaq_xml(feed.raw_xml))
    if xml.tag != "rss" or xml.find("channel") is None:
        raise ValueError("Nasdaq response is not a valid RSS channel")
    if feed.requested_halt_date != day or feed.retrieval_mode != "HISTORICAL":
        raise ValueError("Nasdaq response mode/date mismatch")
    normalized = (dump([asdict(r) for r in feed.records]) + "\n").encode("utf-8")
    bundle_write(folder, {"raw.xml": feed.raw_xml, "normalized.json": normalized},
                 {"kind": "nasdaq-historical-v1", "symbol": symbol, "session_date": str(day),
                  "retrieved_at_et": feed.retrieved_at_et.isoformat(), "url": feed.url,
                  "records": len(feed.records)})


def fetch_minute_bundle(folder, symbol, day, start, stop, ecfg):
    if folder.exists():
        raise FileExistsError(f"One-minute bundle already exists: {folder}")
    # Import and initialize the credentialed client only on explicit request.
    from acquire_observation_overlay_ohlcv import resolve_ecfg
    from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
    ecfg_path = resolve_ecfg(ecfg)
    print("One explicit Schwab price_history call; no application retry.", flush=True)
    password = getpass.getpass("Encrypted config password: ")
    client = None
    try:
        client = make_secure_schwab_client(ecfg_path, password, timeout=30,
                                           call_on_auth=console_auth_callback)
        sent = datetime.now(UTC)
        response = client.price_history(
            symbol, frequencyType="minute", frequency=1, periodType="day",
            startDate=start, endDate=stop, needExtendedHoursData=True,
            needPreviousClose=False,
        )
        received = datetime.now(UTC)
        if not response.ok:
            raise ValueError(f"price_history HTTP {response.status_code}")
        payload, raw = _read_response_payload(response)
        # Preserve successful raw response even if the subsequent analysis
        # detects an unexpected schema or unexpected candle frequency.
        bundle_write(folder, {"price_history_raw.json": raw}, {
            "kind": "schwab-price-history-1m-v1", "symbol": symbol, "session_date": str(day),
            "frequency_minutes_requested": 1, "request_start_et": start.isoformat(),
            "request_end_et": stop.isoformat(), "request_started_utc": sent.isoformat(),
            "response_received_utc": received.isoformat(), "http_status": response.status_code,
            "application_price_history_attempts": 1, "extended_hours": True,
        })
    finally:
        password = None
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--session-date", type=date.fromisoformat, required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--ecfg")
    parser.add_argument("--output-dir", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--fetch-nasdaq", action="store_true")
    actions.add_argument("--fetch-minute", action="store_true")
    args = parser.parse_args(argv)
    day, symbol = args.session_date, args.symbol.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,19}", symbol) or ".." in symbol:
        parser.error("Invalid symbol")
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
    out = (args.output_dir or ROOT / "output" / "historical_halt_anchor" / f"{day}-{symbol}").resolve()
    if out.is_relative_to(root) or root.is_relative_to(out):
        raise ValueError("Experiment output must be outside production data root")
    nasdaq = out / "nasdaq"
    minute = out / "minute"
    if args.fetch_nasdaq:
        fetch_nasdaq_bundle(nasdaq, symbol, day)
    if args.fetch_minute:
        fetch_minute_bundle(minute, symbol, day, request_start, closes, args.ecfg)
    daily = (load_daily_nasdaq_halt_events(Path(matched.nasdaq_events_path), symbol=symbol, session_date=day)
             if matched.nasdaq_events_path else ())
    historical = ()
    if nasdaq.is_dir():
        read_bundle(nasdaq, "nasdaq-historical-v1", symbol, day, ("raw.xml", "normalized.json"))
        historical = load_overlay_halt_intervals(nasdaq / "normalized.json", symbol=symbol, session_date=day)
    bars, extra = {}, None
    if minute.is_dir():
        meta, saved = read_bundle(minute, "schwab-price-history-1m-v1", symbol, day, ("price_history_raw.json",))
        if (meta.get("frequency_minutes_requested") != 1 or
            meta.get("request_start_et") != request_start.isoformat() or
            meta.get("request_end_et") != closes.isoformat()):
            raise ValueError("Minute bundle request parameters mismatch")
        bars, extra = minute_bars(json.loads(saved["price_history_raw.json"]), symbol, request_start, closes)
    quotes = quote_rows(journal, symbol, day)
    regular = [t for t in bars if opens <= t < closes]
    # Keep the independently sourced intervals separate; compare by start,
    # without fabricating a first-observed time for retrospective records.
    key = lambda h: h.start_et.isoformat()
    by_daily = {key(h): h for h in daily}
    by_history = {key(h): h for h in historical}
    chosen = historical if nasdaq.is_dir() else daily
    reports = []
    for halt in chosen:
        if not opens <= halt.start_et < closes:
            continue
        row = halt_report(halt, bars, quotes, closes)
        if not minute.is_dir():
            row["one_minute"] = None
        observed = by_daily.get(key(halt))
        if observed is not None:
            row["nasdaq_first_received_et"] = (
                observed.first_observed_at_utc.astimezone(ET).isoformat()
                if observed.first_observed_at_utc else None)
            row["saved_daily_reported_resumption_et"] = (
                observed.end_et.isoformat() if observed.end_et else None)
        reports.append(row)
    report = {
        "symbol": symbol, "session_date": str(day), "journal": str(journal),
        "controller_phase_saved": matched.controller_phase_saved,
        "regular_open_et": opens.isoformat(), "regular_close_et": closes.isoformat(),
        "valid_realtime_quote_count": len(quotes),
        "first_valid_quote": q_sample(quotes[0] if quotes else None),
        "last_valid_quote": q_sample(quotes[-1] if quotes else None),
        "saved_daily_nasdaq_file": matched.nasdaq_events_path,
        "saved_daily_nasdaq_episodes": len(daily),
        "retrospective_nasdaq_bundle": str(nasdaq) if nasdaq.is_dir() else None,
        "retrospective_nasdaq_episodes": len(historical) if nasdaq.is_dir() else None,
        "starts_only_in_daily": sorted(set(by_daily)-set(by_history)) if nasdaq.is_dir() else None,
        "starts_only_in_retrospective": sorted(set(by_history)-set(by_daily)) if nasdaq.is_dir() else None,
        "resumption_disagreements": [k for k in sorted(set(by_daily)&set(by_history))
                                     if by_daily[k].end_et != by_history[k].end_et],
        "existing_five_minute_inventory": history_inventory(root, plan, day, symbol),
        "one_minute_bundle": str(minute) if minute.is_dir() else None,
        "one_minute_bars_retained": len(bars) if minute.is_dir() else None,
        "regular_minute_slots": int((closes-opens).total_seconds()/60),
        "regular_minute_bars": len(regular) if minute.is_dir() else None,
        "regular_missing_minutes": int((closes-opens).total_seconds()/60)-len(regular) if minute.is_dir() else None,
        "regular_zero_volume_bars": sum(bars[t]["volume"] == 0 for t in regular) if minute.is_dir() else None,
        "response_bars_outside_requested_interval": extra,
        "halt_source": "retrospective Nasdaq feed" if nasdaq.is_dir() else "saved daily Nasdaq receipts",
        "halts": reports, "journal_modified": False, "production_changes": False,
    }
    print(dump(report))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Credential/provider exception bodies may include sensitive details.
        print(f"Historical halt experiment failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1)
