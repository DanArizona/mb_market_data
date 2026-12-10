"""Explicit single-request Massive historical REST pilot. Never a daily worker.

Default invocation is plan-only. The operator must choose --fetch, supply
the shared encrypted configuration file, and unlock it locally.
No automatic retries or redirects.
Only completed historical trading dates, never today's live session.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timezone, timedelta
from decimal import Decimal
import getpass
import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
import tempfile
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.history_preparation import load_history_calendar
from mb_market_data.history_stats import SessionSpec
from mb_market_data.indicator_candle_volume import CumulativeCandleVolume
from mb_market_data.massive_minute_adapter import (
    CertifiedCoverage, MinuteLedger, parse_rest_snapshot, MASSIVE_CANDLE_BASIS,
)
from mb_market_data.observation_overlay import ET
from mb_market_data.reported_volume import MICROSHARES_PER_SHARE, publish_microshares

HOST = "api.massive.com"
LIMIT = 5000
MAX_BODY = 4 * 1024 * 1024
UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def now():
    return datetime.now(UTC)


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Aware timestamp required")
    return value.astimezone(UTC)


def _ms(value):
    return (_utc(value) - EPOCH) // timedelta(milliseconds=1)


def _json(value):
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False).encode("utf-8") + b"\n"


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _write(folder, name, data):
    with (folder / name).open("xb") as f:
        f.write(data)


def request_plan(symbol, session, *, at):
    if (not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,19}", symbol)
            or ".." in symbol):
        raise ValueError("Canonical ticker required")
    if not isinstance(session, SessionSpec):
        raise TypeError("Actual dated session schedule required")
    if session.day >= _utc(at).astimezone(ET).date():
        raise ValueError("Pilot requires an earlier, completed ET session date")
    start = datetime.combine(session.day, time.min, ET)
    end = session.closes_at
    path = (f"/v2/aggs/ticker/{symbol}/range/1/minute/{_ms(start)}/{_ms(end)-1}"
            f"?adjusted=false&sort=asc&limit={LIMIT}")
    return {"symbol": symbol, "session_date": str(session.day),
            "start_utc": _utc(start).isoformat(), "end_utc": _utc(end).isoformat(),
            "regular_open_utc": _utc(session.opens_at).isoformat(),
            "host": HOST, "path": path, "limit": LIMIT,
            "provider": MASSIVE_CANDLE_BASIS.provider,
            "volume_basis": MASSIVE_CANDLE_BASIS.volume_basis}


def fetch_once(path, api_key, *, max_body=MAX_BODY):
    """Fixed host, TLS, Bearer header, no redirects or retry."""
    connection = http.client.HTTPSConnection(HOST, timeout=25)
    try:
        connection.request("GET", path, headers={
            "Authorization": "Bearer " + api_key, "Accept": "application/json",
            "Accept-Encoding": "identity",
        })
        response = connection.getresponse()
        if response.status != 200:
            return response.status, b""
        body = response.read(max_body + 1)
        if len(body) > max_body:
            raise ValueError("Response too large")
        return response.status, body
    finally:
        connection.close()


def _summary_result(result):
    return {"value": result.value, "status": result.status,
            "data_through_utc": result.through_utc.isoformat() if result.through_utc else None,
            "reason": result.reason}


def _validate_api_key(api_key):
    if (not isinstance(api_key, str) or not api_key or not api_key.isascii()
            or not api_key.isprintable() or any(c.isspace() for c in api_key)):
        raise ValueError("Nonblank ASCII API key without whitespace required")
    return api_key


def read_massive_key(ecfg, password):
    """Read only the Massive entry from the existing encrypted vault.

    The generic reader decrypts the dictionary locally, but returns only
    the requested entry. No Schwab client, token database, or vault write.
    Lazy import keeps plan-only and synthetic tests independent of mb_tools.
    """
    from mb_tools.secure_config import read_ecfg_value
    return _validate_api_key(read_ecfg_value(ecfg, "MASSIVE_API_KEY", password))


def run_pilot(root, symbol, session, api_key, *, clock=now, transport=fetch_once):
    started = _utc(clock())
    plan = request_plan(symbol, session, at=started)
    _validate_api_key(api_key)

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{session.day}-{symbol}-", dir=root))
    report = {"result": "BLOCKED", "symbol": symbol, "session_date": str(session.day),
              "provider": "Massive", "application_requests": 0,
              "evidence_folder": str(folder), "production_changes": False,
              "stream_verified": False, "historical_reference_prepared": False}

    def finish():
        _write(folder, "result.json", _json(report))
        return report

    _write(folder, "plan.json", _json(plan))
    report["application_requests"] = 1
    try:
        status, raw = transport(plan["path"], api_key)
        receipt = _utc(clock())
    except Exception as error:
        # Exception strings from HTTP libraries can contain request credentials.
        report.update(result="TRANSPORT_ERROR", error_type=type(error).__name__)
        return finish()
    report["http_status"] = status
    metadata = {**plan, "started_at_utc": started.isoformat(),
                "received_at_utc": receipt.isoformat(), "http_status": status}
    if status != 200:
        report["result"] = "HTTP_ERROR"
        _write(folder, "receipt.json", _json(metadata))
        return finish()
    if (not isinstance(raw, bytes) or len(raw) > MAX_BODY
            or api_key.encode("ascii") in raw):
        report["result"] = "UNSAFE_OR_OVERSIZED_RESPONSE"
        _write(folder, "receipt.json", _json(metadata))
        return finish()

    # Retain original successful HTTP bytes even when semantic parsing fails.
    # The key is never put in the URL, report, manifest or error text.
    metadata["raw_sha256"] = _sha(raw)
    proof = _json(metadata)
    _write(folder, "raw.json", raw)
    _write(folder, "receipt.json", proof)
    try:
        if receipt < started:
            raise ValueError("Receipt clock moved backwards")
        start = datetime.fromisoformat(plan["start_utc"])
        end = datetime.fromisoformat(plan["end_utc"])
        batch = parse_rest_snapshot(raw, symbol=symbol, requested_start=start,
                                    requested_end=end, received_at=receipt, limit=LIMIT)
        ledger = MinuteLedger(symbol, session.day)
        ledger.apply(batch)
        coverage = CertifiedCoverage(symbol, session.day, start, end, receipt, _sha(proof))
        evidence = ledger.five_minute_evidence(coverage, observed_at=receipt)
        snapshot = evidence.to_indicator_input()
        state = CumulativeCandleVolume.from_input(
            symbol=symbol, session_date=session.day, session_open=session.opens_at,
            session_close=session.closes_at, snapshot=snapshot)
        # This is a retrospective computation, not a claim of live availability.
        values = state.evaluate(at=session.closes_at, live_mode=False)
        regular = tuple(b for b in batch.bars if _utc(session.opens_at) <= b.start_utc)
        preopen = tuple(b for b in batch.bars if b.end_utc <= _utc(session.opens_at))
        reg_micros = sum(b.volume_micros for b in regular)
        pre_micros = sum(b.volume_micros for b in preopen)
        direct_regular = publish_microshares(reg_micros)
        direct_preopen = publish_microshares(pre_micros)
        numeric_match = bool(regular and values.regular.status == "ready"
                             and direct_regular is not None and values.regular.value == direct_regular
                             and values.overnight.status == "ready"
                             and direct_preopen is not None and values.overnight.value == direct_preopen)
    except Exception as error:
        report.update(result="INVALID_RESPONSE_OR_INPUT", error_type=type(error).__name__)
        return finish()

    _write(folder, "five-minute-manifest.json", evidence.manifest)
    _write(folder, "normalized-five-minute.json", _json([
        {"symbol": b.symbol, "start_et": b.start_utc.astimezone(ET).isoformat(),
         "open": str(b.open), "high": str(b.high), "low": str(b.low), "close": str(b.close),
         "volume_micros": b.volume_micros}
        for b in evidence.bars
    ]))
    report.update(result="PASS" if numeric_match else "NO_NUMERIC_MATCH",
                  minute_bars=len(batch.bars), regular_minute_bars=len(regular),
                  preopen_minute_bars=len(preopen),
                  fractional_minute_bars=sum(b.volume_micros % MICROSHARES_PER_SHARE != 0
                                             for b in batch.bars),
                  five_minute_bars=len(evidence.bars),
                  first_minute_et=batch.bars[0].start_utc.astimezone(ET).isoformat() if batch.bars else None,
                  last_minute_et=batch.bars[-1].start_utc.astimezone(ET).isoformat() if batch.bars else None,
                  direct_regular_volume_micros=reg_micros, direct_preopen_volume_micros=pre_micros,
                  computed_regular_volume=_summary_result(values.regular),
                  computed_preopen_volume=_summary_result(values.overnight),
                  numeric_match=numeric_match, source_id=snapshot.source_id,
                  raw_sha256=metadata["raw_sha256"],
                  availability_policy="retrospective_complete_rest_request_as_reported",
                  received_at_utc=receipt.isoformat())
    return finish()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="MSFT")
    parser.add_argument("--session-date", required=True, type=date.fromisoformat)
    parser.add_argument("--ecfg", type=Path, help="Existing shared encrypted credentials file")
    parser.add_argument("--fetch", action="store_true", help="One real HTTPS request after local vault unlock")
    args = parser.parse_args(argv)
    stage = "plan"
    try:
        session = load_history_calendar(args.session_date).target
        plan = request_plan(args.symbol, session, at=now())
        if not args.fetch:
            print(_json({"result": "PLAN_ONLY", "application_requests": 0, **plan}).decode())
            return 0
        stage = "credentials"
        if args.ecfg is None or args.ecfg.suffix.lower() != ".ecfg" or not args.ecfg.is_file():
            raise ValueError("Existing encrypted configuration file required with --fetch")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Encrypted configuration password (hidden): ")
        try:
            key = read_massive_key(args.ecfg, password)
        finally:
            password = None
        stage = "acquisition"
        try:
            report = run_pilot(ROOT / "output" / "massive-rest-pilot", args.symbol, session, key)
        finally:
            key = None
        print(_json(report).decode())
        return 0 if report["result"] == "PASS" else 1
    except (Exception, KeyboardInterrupt) as error:
        # Never display a stack trace or any possibly credential-bearing text.
        failure = {"result": "BLOCKED", "stage": stage, "error_type": type(error).__name__}
        if stage != "acquisition":
            failure["application_requests"] = 0
        print(_json(failure).decode())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
