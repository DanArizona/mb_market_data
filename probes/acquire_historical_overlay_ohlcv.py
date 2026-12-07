"""Attended, one-symbol historical Overlay OHLCV acquisition.

Default: read-only preflight. --fetch: at most one application price_history
request, only after validating the finished journal and checking saved sources.
No quote-journal, indicator-store, daily-controller or live-cache writes.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import getpass
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.acquisition_health import operation_lock
from mb_market_data.indicator_session import load_indicator_session_bounds
from mb_market_data.observation_overlay import ET
from mb_market_data.overlay_historical_evidence import (
    HistoricalEvidenceReader, _symbol, minute_bars, aggregate_five,
)
from mb_market_data.overlay_session_catalog import inspect_session

UTC = timezone.utc


def utcnow():
    return datetime.now(UTC)


def _clock(clock):
    value = clock()
    if value.utcoffset() is None:
        raise ValueError("Acquisition clock must be timezone-aware")
    return value.astimezone(UTC)


def destination(reader, symbol, market_data_root):
    root = Path(market_data_root).resolve()
    evidence = reader.root.resolve()
    folder = (evidence / f"{reader.day}-{symbol}" / "minute").resolve()
    if (evidence.is_relative_to(root) or root.is_relative_to(evidence)
            or not folder.is_relative_to(evidence) or folder.is_relative_to(root)):
        raise ValueError("Historical experiment evidence must be outside the market data root")
    return folder


def inspect_request(reader, symbol, folder):
    evidence = reader.for_symbol(symbol)
    retained_minute = folder.exists()
    # Existing one-minute bundles, even empty, must not be overwritten.
    # Complete native regular-session scope is sufficient for this first
    # acquisition policy; a future explicit minute-resolution upgrade is separate.
    needed = (not retained_minute
              and evidence.coverage_status in ("unacquired","partial_request"))
    return {
        "symbol":symbol,"session_date":str(reader.day),
        "source_before":evidence.candle_source,
        "coverage_before":evidence.coverage_status,
        "five_minute_candles_before":len(evidence.cache.candles) if evidence.cache else 0,
        "minute_bundle_exists":retained_minute,
        "request_needed":needed,
        "request_start_et":reader.start.isoformat(),
        "request_end_et":reader.closes.isoformat(),
        "frequency_minutes":1,"extended_hours":True,
        "output_directory":str(folder),
        "note_before":evidence.note,
    }


def publish(folder, raw, meta):
    """Keep exact successful bytes and manifest; publish by one directory rename."""
    if folder.exists():
        raise FileExistsError("Retained minute evidence cannot be overwritten")
    folder.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pending-",dir=folder.parent) as temp:
        staging = Path(temp)/"bundle"
        staging.mkdir()
        (staging/"price_history_raw.json").write_bytes(raw)
        manifest = dict(meta,sha256={"price_history_raw.json":hashlib.sha256(raw).hexdigest()})
        (staging/"manifest.json").write_text(
            json.dumps(manifest,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        if folder.exists():
            raise FileExistsError("Retained minute evidence cannot be overwritten")
        staging.rename(folder)


def run(reader, symbol, *, market_data_root, fetch=False, client_factory=None,
        clock=utcnow, close_client=True):
    symbol = _symbol(symbol)
    if _clock(clock) < reader.closes:
        raise ValueError("Only completed sessions may be acquired")
    folder = destination(reader,symbol,market_data_root)
    result = inspect_request(reader,symbol,folder)
    result.update(fetch_enabled=fetch,application_price_history_attempts=0,
                  production_changes=False,viewer_modified=False)
    if not fetch or not result["request_needed"]:
        result["status"] = "PLAN_ONLY" if result["request_needed"] else "REUSE_EXISTING"
        return result

    # Recheck under the existing OS-owned operation lease. The reader is
    # deliberately not a writer, and no client exists before this gate.
    with operation_lock("historical-overlay-minute:"+str(folder).casefold()):
        result.update(inspect_request(reader,symbol,folder))
        if not result["request_needed"]:
            result["status"]="REUSE_EXISTING"
            return result
        if client_factory is None:
            raise ValueError("Explicit acquisition needs an attended client factory")
        client = None
        try:
            client = client_factory()
            sent = _clock(clock)
            if sent < reader.closes:
                raise ValueError("Request clock precedes session close")
            result["application_price_history_attempts"]=1
            response = client.price_history(
                symbol,frequencyType="minute",frequency=1,periodType="day",
                startDate=reader.start,endDate=reader.closes,
                needExtendedHoursData=True,needPreviousClose=False,
            )
            received = _clock(clock)
            result["http_status"]=getattr(response,"status_code",None)
            if not getattr(response,"ok",False) or result["http_status"]!=200:
                result["status"]="HTTP_ERROR"
                return result
            if received < sent:
                raise ValueError("Acquisition receipt clock regressed")
            raw = getattr(response,"content",None)
            if not isinstance(raw,bytes) or not raw:
                raise ValueError("Exact provider response bytes are required")
            bars = minute_bars(json.loads(raw),symbol,reader.start,reader.closes)
            # Validate aggregation before publishing a discoverable bundle.
            aggregate_five(symbol,bars)
            publish(folder,raw,{
                "kind":"schwab-price-history-1m-v1","symbol":symbol,"session_date":str(reader.day),
                "frequency_minutes_requested":1,"extended_hours":True,
                "request_start_et":reader.start.isoformat(),"request_end_et":reader.closes.isoformat(),
                "request_started_utc":sent.isoformat(),"response_received_utc":received.isoformat(),
                "http_status":200,"application_price_history_attempts":1,
                "sdk_transport_attempts":"not_measured",
            })
        except Exception as error:
            # Never emit SDK exceptions that may contain credential details.
            result.update(status="ACQUISITION_ERROR",error_type=type(error).__name__)
            return result
        finally:
            if close_client and client is not None:
                close = getattr(client,"close",None)
                if callable(close):
                    try:
                        close()
                    except Exception as error:
                        result["client_close_error_type"]=type(error).__name__

        # Read the published bytes using the exact viewer discovery mechanism.
        try:
            after = reader.for_symbol(symbol)
        except Exception as error:
            result.update(status="SAVED_BUT_READBACK_FAILED",error_type=type(error).__name__)
            return result
        result.update(status="SAVED",source_after=after.candle_source,
                      coverage_after=after.coverage_status,
                      retained_minute_bars=len(bars),
                      regular_minute_bars=sum(reader.opens<=b.start_et<reader.closes for b in bars),
                      five_minute_candles_after=len(after.cache.candles) if after.cache else 0,
                      source_payload_sha256=hashlib.sha256(raw).hexdigest(),
                      note_after=after.note)
        return result


def completed_reader(market_data_root, evidence_root, day):
    matched = inspect_session(market_data_root,day)
    if matched.controller_phase_saved not in ("FINISHED","FINISHED_WITH_FINDINGS"):
        raise ValueError("Historical acquisition requires a completed saved daily session")
    bounds = load_indicator_session_bounds(matched.journal_path,day)
    if bounds is None:
        raise ValueError("Missing identity-matched session boundaries")
    plan = json.loads(Path(matched.plan_path).read_text(encoding="utf-8"))
    return HistoricalEvidenceReader(evidence_root,session_date=day,opens=bounds[0],
        closes=bounds[1],daily_events_path=matched.nasdaq_events_path,
        market_data_root=market_data_root,live_ohlcv_root=plan.get("overlay_ohlcv_evidence_root"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root",type=Path,required=True)
    parser.add_argument("--historical-evidence-root",type=Path,required=True)
    parser.add_argument("--session-date",type=date.fromisoformat,required=True)
    parser.add_argument("--symbol",required=True)
    parser.add_argument("--fetch",action="store_true")
    parser.add_argument("--ecfg")
    args = parser.parse_args(argv)

    def attended_client():
        # These imports and the password prompt are reachable only after the
        # local checks and explicit --fetch.
        from acquire_observation_overlay_ohlcv import resolve_ecfg
        from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
        ecfg = resolve_ecfg(args.ecfg)
        print("One application-level Schwab price_history request; no application retry.",file=sys.stderr,flush=True)
        password = getpass.getpass("Encrypted config password: ")
        try:
            return make_secure_schwab_client(ecfg,password,timeout=30,call_on_auth=console_auth_callback)
        finally:
            password = None

    try:
        reader = completed_reader(args.market_data_root,args.historical_evidence_root,args.session_date)
        report = run(reader,args.symbol,market_data_root=args.market_data_root,
                     fetch=args.fetch,client_factory=attended_client)
        print(json.dumps(report,indent=2,allow_nan=False))
        return 0 if report["status"] in ("PLAN_ONLY","REUSE_EXISTING","SAVED") else 2
    except Exception as error:
        print(f"Historical OHLCV preflight failed: {type(error).__name__}",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
