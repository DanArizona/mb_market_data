"""Bounded actual 30-session Massive REST history preparation.

Plan-only by default. --fetch requires a shared encrypted vault unlock.
One symbol; exactly two completed 15-session range GETs; no retries, no
pagination, no production/cache writes, no live claims.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal
import getpass
import json
from pathlib import Path
import tempfile
import warnings

from probe_massive_rest_pilot import (
    ROOT, HOST, now, _utc, _ms, _json, _sha, _write, _validate_api_key,
    read_massive_key, fetch_once, request_plan,
)
from mb_market_data.history_preparation import load_history_calendar
from mb_market_data.history_stats import HistoryRequest
from mb_market_data.massive_minute_adapter import (
    MASSIVE_CANDLE_BASIS, CertifiedCoverage, MinuteLedger, parse_rest_range,
)
from mb_market_data.normalized_history import prepare_normalized_history
from mb_market_data.observation_overlay import ET

LIMIT = 50_000
MAX_BODY = 16 * 1024 * 1024
MINUTE = timedelta(minutes=1)


def history_request(symbol, target):
    calendar = load_history_calendar(target)
    return HistoryRequest(symbol, calendar.target, calendar.prior_sessions,
                          calendar_version=calendar.calendar_version,
                          provider=MASSIVE_CANDLE_BASIS.provider,
                          volume_basis=MASSIVE_CANDLE_BASIS.volume_basis)


def plan_history(request, *, at):
    at = _utc(at)
    if (not isinstance(request, HistoryRequest) or request.lookback_sessions != 30
            or (request.provider, request.volume_basis) !=
               (MASSIVE_CANDLE_BASIS.provider, MASSIVE_CANDLE_BASIS.volume_basis)
            or request.prior_sessions[-1].day >= at.astimezone(ET).date()):
        raise ValueError("Exactly 30 completed prior sessions on the Massive candidate basis required")
    plans = []
    for index in (0, 15):
        sessions = request.prior_sessions[index:index+15]
        # Reuse the canonical ticker and completed-day guard.
        request_plan(request.symbol, sessions[-1], at=at)
        start, end = _utc(sessions[0].opens_at), _utc(sessions[-1].closes_at)
        possible = (end-start)//MINUTE
        if not 0 < possible <= LIMIT:
            raise ValueError("Planned range exceeds the maximum possible base aggregates")
        path = (f"/v2/aggs/ticker/{request.symbol}/range/1/minute/{_ms(start)}/{_ms(end)-1}"
                f"?adjusted=false&sort=asc&limit={LIMIT}")
        plans.append({"host": HOST, "path": path, "symbol": request.symbol,
                      "start_utc": start.isoformat(), "end_utc": end.isoformat(),
                      "limit": LIMIT, "possible_minutes": possible,
                      "sessions": [s.to_dict() for s in sessions]})
    return tuple(plans)


def fetch_range(path, key):
    return fetch_once(path, key, max_body=MAX_BODY)


def _direct_median(bars_by_day, request, boundary):
    """Independent minute sums; no five-minute candles or floating arithmetic."""
    elapsed = boundary - _utc(request.target.opens_at)
    totals = []
    for session in request.prior_sessions:
        cutoff = min(_utc(session.opens_at) + elapsed, _utc(session.closes_at))
        totals.append(sum(b.volume_micros for b in bars_by_day[session.day]
                          if b.end_utc <= cutoff))
    totals.sort()
    return Decimal(totals[14]+totals[15]) / Decimal(2_000_000)


def run_history(root, request, key, *, clock=now, transport=fetch_range):
    started = _utc(clock())
    plans = plan_history(request, at=started)
    _validate_api_key(key)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{request.target.day}-{request.symbol}-",dir=root))
    report = {"result":"BLOCKED", "provider":"Massive", "symbol":request.symbol,
              "target_session":str(request.target.day), "application_requests":0,
              "planned_requests":len(plans), "expected_prior_sessions":30,
              "evidence_folder":str(folder), "production_changes":False,
              "stream_verified":False, "historical_reference_prepared":False}
    def finish():
        _write(folder,"result.json",_json(report))
        return report

    request_dict = request.to_dict()
    request_dict["missing_interval_policy"] = "certified_nonempty_regular_session_reported_volume_v1"
    _write(folder,"plan.json",_json({"request":request_dict,"ranges":plans}))
    sources, native, days, receipts = {}, {}, [], []
    report["ranges"] = []
    stage = "transport"
    try:
        for index, plan in enumerate(plans):
            name = f"range-{index+1}"
            stage = "transport"
            sent = _utc(clock())
            report["application_requests"] += 1
            status, raw = transport(plan["path"],key)
            received = _utc(clock())
            if received < sent or sent < started or (receipts and sent < receipts[-1]):
                raise ValueError("Receipt clock moved backwards")
            receipts.append(received)
            receipt = {**plan,"http_status":status,"started_at_utc":sent.isoformat(),
                       "received_at_utc":received.isoformat()}
            rr = {"range":index+1,"http_status":status,"sessions":len(plan["sessions"])}
            report["ranges"].append(rr)
            if status != 200:
                _write(folder,name+"-receipt.json",_json(receipt))
                report["result"] = "HTTP_ERROR"
                return finish()
            if not isinstance(raw,bytes) or len(raw)>MAX_BODY or key.encode("ascii") in raw:
                _write(folder,name+"-receipt.json",_json(receipt))
                report["result"] = "UNSAFE_OR_OVERSIZED_RESPONSE"
                return finish()
            receipt["raw_sha256"] = _sha(raw)
            proof = _json(receipt)
            _write(folder,name+"-raw.json",raw)
            _write(folder,name+"-receipt.json",proof)
            stage = "range_validation"
            batch = parse_rest_range(raw,symbol=request.symbol,
                       requested_start=datetime.fromisoformat(plan["start_utc"]),
                       requested_end=datetime.fromisoformat(plan["end_utc"]),
                       received_at=received,limit=LIMIT)
            rr.update(minute_bars=len(batch.bars),raw_sha256=receipt["raw_sha256"])
            for session in request.prior_sessions[index*15:(index+1)*15]:
                start,end = _utc(session.opens_at),_utc(session.closes_at)
                ledger = MinuteLedger(request.symbol,session.day)
                ledger.apply_rest_range_for_session(batch,start=start,end=end)
                coverage = CertifiedCoverage(request.symbol,session.day,start,end,received,_sha(proof))
                evidence = ledger.five_minute_evidence(coverage,observed_at=received)
                snapshot = evidence.to_indicator_input()
                sources[session.day] = snapshot
                native[session.day] = ledger.minute_bars
                total = sum(b.volume_micros for b in ledger.minute_bars)
                if total != sum(b.volume_micros for b in evidence.bars):
                    raise ValueError("Daily minute and rollup volume mismatch")
                _write(folder,f"{session.day}-manifest.json",evidence.manifest)
                _write(folder,f"{session.day}-five-minute.json",_json([
                    {"start_utc":b.start_utc.isoformat(),"open":str(b.open),"high":str(b.high),
                     "low":str(b.low),"close":str(b.close),"volume_micros":b.volume_micros}
                    for b in evidence.bars]))
                days.append({"day":str(session.day),"source_id":snapshot.source_id,
                             "regular_minute_bars":len(ledger.minute_bars),
                             "expected_regular_minutes":(end-start)//MINUTE,
                             "five_minute_bars":len(evidence.bars),
                             "regular_volume_micros":total,
                             "fractional_minute_bars":sum(b.volume_micros%1_000_000!=0 for b in ledger.minute_bars)})
            rr["regular_minute_bars"] = sum(d["regular_minute_bars"] for d in days[-15:])
        stage = "history_preparation"
        prepared = _utc(clock())
        if prepared < receipts[-1]:
            raise ValueError("Preparation clock precedes receipt")
        baseline = prepare_normalized_history(request,sources,prepared_at_utc=prepared)
        _write(folder,"session-summary.json",_json(days))
        _write(folder,"prepared-baseline.json",_json(baseline.to_dict()))
        stage = "independent_median_check"
        matches = 0
        for i, point in enumerate(baseline.points,1):
            boundary = _utc(request.target.opens_at)+timedelta(minutes=5*i)
            if point.median_volume is not None and point.contributing_sessions==30:
                if Decimal(str(point.median_volume)) == _direct_median(native,request,boundary):
                    matches += 1
        expected = (_utc(request.target.closes_at)-_utc(request.target.opens_at))//timedelta(minutes=5)
        passed = baseline.status=="ready" and len(sources)==30 and matches==len(baseline.points)==expected
        report.update(result="PASS" if passed else "REFERENCE_UNAVAILABLE_OR_MISMATCH",
                      prior_sessions_with_data=sum(bool(native[d]) for d in native),
                      first_prior_session=str(request.prior_sessions[0].day),
                      last_prior_session=str(request.prior_sessions[-1].day),
                      short_sessions=[d["day"] for d in days if d["expected_regular_minutes"]<390],
                      regular_minute_bars=sum(d["regular_minute_bars"] for d in days),
                      expected_regular_minutes=sum(d["expected_regular_minutes"] for d in days),
                      fractional_regular_minute_bars=sum(d["fractional_minute_bars"] for d in days),
                      regular_five_minute_bars=sum(d["five_minute_bars"] for d in days),
                      reference_status=baseline.status,reference_points=len(baseline.points),
                      independently_matched_points=matches,expected_reference_points=expected,
                      first_boundary_median=baseline.points[0].median_volume,
                      closing_boundary_median=baseline.points[-1].median_volume,
                      historical_reference_prepared=passed,
                      prepared_at_utc=prepared.isoformat(),
                      source_fingerprint=baseline.source_fingerprint,
                      request_key=baseline.request_key,
                      availability_policy="retrospective_at_actual_receipt_not_target_open")
    except Exception as error:
        report.update(result="BLOCKED",stage=stage,error_type=type(error).__name__)
    return finish()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol",default="MSFT")
    parser.add_argument("--target-session",required=True,type=date.fromisoformat)
    parser.add_argument("--ecfg",type=Path)
    parser.add_argument("--fetch",action="store_true")
    args=parser.parse_args(argv)
    stage="plan"
    try:
        request=history_request(args.symbol,args.target_session)
        plans=plan_history(request,at=now())
        if not args.fetch:
            print(_json({"result":"PLAN_ONLY","application_requests":0,
                         "planned_requests":len(plans),"ranges":plans}).decode())
            return 0
        stage="credentials"
        if args.ecfg is None or args.ecfg.suffix.lower()!=".ecfg" or not args.ecfg.is_file():
            raise ValueError("Existing encrypted configuration file required")
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            password=getpass.getpass("Encrypted configuration password (hidden): ")
        try:
            key=read_massive_key(args.ecfg,password)
        finally:
            password=None
        stage="acquisition"
        try:
            report=run_history(ROOT/"output"/"massive-history-pilot",request,key)
        finally:
            key=None
        print(_json(report).decode())
        return 0 if report["result"]=="PASS" else 1
    except (Exception,KeyboardInterrupt) as error:
        failure={"result":"BLOCKED","stage":stage,"error_type":type(error).__name__}
        if stage!="acquisition":
            failure["application_requests"]=0
        print(_json(failure).decode())
        return 1


if __name__=="__main__":
    raise SystemExit(main())
