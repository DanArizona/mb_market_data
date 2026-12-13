"""Bounded MSFT 2026-12-09 historical second-to-minute comparison.

Plan-only by default. One explicit regular-session unadjusted REST request.
Retain raw response and actual receipt time; never claim live availability.
No production, cache, journal, or existing historical evidence writes.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
import csv
import getpass
import gzip
import io
import json
from pathlib import Path
import tempfile
import warnings

from probe_massive_rest_pilot import (
    ROOT, HOST, now, _utc, _ms, _json, _sha, _write,
    _validate_api_key, read_massive_key, fetch_once,
)
from mb_market_data.history_preparation import load_history_calendar
from mb_market_data.observation_overlay import ET

DAY = date(2026, 12, 9)
SYMBOL = "MSFT"
SECOND = 1000
MINUTE = 60 * SECOND
LIMIT = 50_000
MAX_BODY = 8 * 1024 * 1024
MICROS = 1_000_000
FLAT_PATH = Path("output/massive-flat-file-pilot/2026/12/2026-12-09.csv.gz")
FLAT_SHA = "76a167617d856254eb866c61aab6b0be1f3f61826ebd4673feb2140024dde226"
HISTORY_PATH = Path("output/massive-history-pilot/2026-12-10-MSFT-wt1qidp5")


@dataclass(frozen=True)
class Bar:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_micros: int
    transactions: int | None


def require(ok, message):
    if not ok:
        raise ValueError(message)


def exact(value):
    require(not isinstance(value, bool) and isinstance(value, (int, str, Decimal)),
            "Exact decimal required")
    value = Decimal(value)
    require(value.is_finite(), "Nonfinite field")
    return value


def microshares(value):
    numerator, denominator = exact(value).as_integer_ratio()
    n, rem = divmod(numerator * MICROS, denominator)
    require(n >= 0 and rem == 0, "Negative or sub-microshare volume")
    return n


def shares(value):
    return str(Decimal(value) / MICROS)


def make_bar(o, h, l, c, v, n):
    o, h, l, c = map(exact, (o,h,l,c))
    require(l > 0 and l <= min(o,c) <= max(o,c) <= h, "Invalid OHLC")
    require(n is None or (type(n) is int and n >= 0), "Invalid transaction count")
    return Bar(o,h,l,c,microshares(v),n)


def decode(raw):
    def bad_constant(value):
        raise ValueError("Nonfinite JSON constant")
    return json.loads(raw, parse_float=Decimal, parse_constant=bad_constant)


def parse_rest(raw, start, end, step, *, limit=LIMIT, symbol=SYMBOL):
    """A matching non-paginated response; sparse intervals are retained as gaps."""
    require(type(start) is int and type(end) is int and step in (SECOND,MINUTE)
            and start < end and start % step == end % step == 0
            and (end-start)//step < limit, "Invalid or insufficiently bounded range")
    p = decode(raw)
    require(isinstance(p,dict) and p.get("ticker")==symbol
            and p.get("status")=="OK" and p.get("adjusted") is False
            and not p.get("next_url"), "Wrong, adjusted, incomplete or paginated response")
    rows = p.get("results", [])
    require(isinstance(rows,list) and type(p.get("resultsCount")) is int
            and p["resultsCount"] == len(rows) and len(rows) < limit,
            "Response count mismatch or limit reached")
    if "queryCount" in p:
        require(type(p["queryCount"]) is int and 0 <= p["queryCount"] < limit,
                "Base aggregate limit reached or invalid")
    out = {}
    prev = start-step
    for r in rows:
        t = r["t"]
        require(type(t) is int and start <= t < end and t % step == 0 and t > prev,
                "Unordered, duplicate, unaligned or out-of-range timestamp")
        require(all(type(r[k]) in (int,Decimal) for k in ("o","h","l","c","v")),
                "Invalid numeric REST field")
        out[t] = make_bar(r["o"],r["h"],r["l"],r["c"],r["v"],r.get("n"))
        prev = t
    return out


def read_flat(raw, start, end):
    require(_sha(raw)==FLAT_SHA, "Previously qualified flat-file digest changed")
    out = {}
    with gzip.open(io.BytesIO(raw),"rt",encoding="utf-8-sig",newline="") as f:
        for r in csv.DictReader(f):
            if r["ticker"] != SYMBOL:
                continue
            ns = int(r["window_start"])
            if not start*1_000_000 <= ns < end*1_000_000:
                continue
            require(ns % (MINUTE*1_000_000) == 0, "Unaligned flat-file timestamp")
            t = ns//1_000_000
            require(t not in out, "Duplicate flat-file timestamp")
            out[t] = make_bar(*(r[k] for k in ("open","high","low","close","volume")),
                              int(r["transactions"]) if r["transactions"] else None)
    return out


def read_reference(root, start, end):
    """Reverify the known retained minute sources before a new network request."""
    root = Path(root)
    folder = root/HISTORY_PATH
    plan_raw = (folder/"plan.json").read_bytes()
    plan = json.loads(plan_raw)
    result = json.loads((folder/"result.json").read_bytes())
    ranges = plan["ranges"]
    require(len(ranges)==2 and result["result"]=="PASS"
            and result["historical_reference_prepared"] is True, "Unqualified history bundle")
    rplan = ranges[1]
    receipt_raw = (folder/"range-2-receipt.json").read_bytes()
    receipt = json.loads(receipt_raw)
    raw = (folder/"range-2-raw.json").read_bytes()
    require(all(receipt.get(k)==v for k,v in rplan.items())
            and receipt.get("http_status")==200 and receipt.get("raw_sha256")==_sha(raw)
            and result["ranges"][1]["raw_sha256"]==_sha(raw)
            and rplan["host"]==HOST and rplan["symbol"]==SYMBOL,
            "History receipt or source identity mismatch")
    sent, received = (_utc(datetime.fromisoformat(receipt[k]))
                      for k in ("started_at_utc","received_at_utc"))
    require(sent <= received, "Invalid reference receipt timing")
    lo,hi = (_ms(datetime.fromisoformat(rplan[k])) for k in ("start_utc","end_utc"))
    require(lo <= start < end <= hi and rplan["limit"]==LIMIT
            and rplan["path"]==f"/v2/aggs/ticker/{SYMBOL}/range/1/minute/{lo}/{hi-1}?adjusted=false&sort=asc&limit={LIMIT}",
            "Wrong minute source request or coverage")
    native = parse_rest(raw,lo,hi,MINUTE)
    rest = {t:b for t,b in native.items() if start <= t < end}
    flat_raw = (root/FLAT_PATH).read_bytes()
    flat = read_flat(flat_raw,start,end)
    require(set(rest)==set(range(start,end,MINUTE)) and rest==flat,
            "Retained regular-session minute sources disagree or are incomplete")
    require(all(b.transactions is not None for b in rest.values()),
            "Reference transaction counts unavailable")
    return rest, dict(history_folder=str(HISTORY_PATH),
                      minute_raw_sha256=_sha(raw), minute_receipt_sha256=_sha(receipt_raw),
                      minute_plan_sha256=_sha(plan_raw), minute_received_at_utc=received.isoformat(),
                      flat_file=str(FLAT_PATH), flat_file_sha256=_sha(flat_raw),
                      reference_minute_bars=len(rest), reference_exact_fields=len(rest)*6)


def build_plan(root, *, at):
    session = load_history_calendar(DAY).target
    require(session.day==DAY and DAY < _utc(at).astimezone(ET).date(),
            "Earlier completed session required")
    start,end = _ms(session.opens_at),_ms(session.closes_at)
    require((end-start)//SECOND==23400 and start%MINUTE==end%MINUTE==0,
            "Unexpected regular-session schedule")
    reference,proof = read_reference(root,start,end)
    plan = dict(symbol=SYMBOL,session_date=str(DAY),provider="Massive",host=HOST,
                adjusted=False,limit=LIMIT,interval_seconds=1,start_ms=start,end_ms_exclusive=end,
                regular_open_utc=_utc(session.opens_at).isoformat(),
                regular_close_utc=_utc(session.closes_at).isoformat(),
                possible_seconds=(end-start)//SECOND,
                path=f"/v2/aggs/ticker/{SYMBOL}/range/1/second/{start}/{end-1}?adjusted=false&sort=asc&limit={LIMIT}",
                reference=proof)
    return plan, reference


def rollup(seconds):
    """First/last observed second, extrema, exact integer microshare sum.
    No invented prices or seconds. Missing transaction counts remain unknown.
    """
    groups = {}
    for t,b in sorted(seconds.items()):
        require(t % SECOND==0,"Unaligned second")
        groups.setdefault(t//MINUTE*MINUTE,[]).append(b)
    return {t:Bar(bars[0].open,max(b.high for b in bars),min(b.low for b in bars),
                  bars[-1].close,sum(b.volume_micros for b in bars),
                  sum(b.transactions for b in bars)
                  if all(b.transactions is not None for b in bars) else None)
            for t,bars in groups.items()}


def bar_rows(bars):
    return [{"t":t,**{f.name:(str(v) if isinstance(v,Decimal) else v)
                      for f in fields(Bar) for v in (getattr(b,f.name),)}}
            for t,b in sorted(bars.items())]


def compare(derived, reference):
    common = sorted(derived.keys() & reference.keys())
    metrics = {}
    for f in fields(Bar):
        pairs = [(t,getattr(derived[t],f.name),getattr(reference[t],f.name)) for t in common]
        valid = [(t,a,b) for t,a,b in pairs if a is not None and b is not None]
        metrics[f.name] = dict(compared=len(valid),
            exact_matches=sum(a==b for _,a,b in valid),unknown=len(pairs)-len(valid),
            max_absolute_difference=str(max(abs(a-b) for _,a,b in valid)) if valid else None,
            mismatch_samples=[dict(start_ms=t,derived=str(a),reference=str(b))
                              for t,a,b in valid if a!=b][:5])
    left = sorted(derived.keys()-reference.keys())
    right = sorted(reference.keys()-derived.keys())
    equal = bool(reference) and not left and not right and all(
        v["compared"]==v["exact_matches"]==len(reference) for v in metrics.values())
    av,bv = (sum(b.volume_micros for b in x.values()) for x in (derived,reference))
    return dict(exact_agreement=equal,matched_minutes=len(common),
                derived_only_minutes=left,reference_only_minutes=right,
                fields=metrics,derived_total_volume_shares=shares(av),
                reference_total_volume_shares=shares(bv),
                total_volume_difference_shares=shares(av-bv))


def fetch_seconds(path,key):
    return fetch_once(path,key,max_body=MAX_BODY)


def run(root, plan, reference, key, *, clock=now, transport=fetch_seconds,
        day=DAY, symbol=SYMBOL):
    _validate_api_key(key)
    root = Path(root)
    root.mkdir(parents=True,exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{day}-{symbol}-",dir=root))
    report = dict(result="BLOCKED",symbol=symbol,session_date=str(day),
                  application_requests=0,production_changes=False,
                  availability_policy="retrospective_actual_receipt_not_live",
                  evidence_folder=str(folder.resolve()))
    def finish():
        _write(folder,"result.json",_json(report))
        return report
    _write(folder,"plan.json",_json(plan))
    _write(folder,"reference-minute.json",_json(bar_rows(reference)))
    stage = "transport"
    try:
        sent = _utc(clock())
        report["application_requests"] = 1
        status,raw = transport(plan["path"],key)
        received = _utc(clock())
        receipt = {**plan,"http_status":status,"started_at_utc":sent.isoformat(),
                   "received_at_utc":received.isoformat()}
        report.update(http_status=status,received_at_utc=received.isoformat())
        if status != 200:
            _write(folder,"receipt.json",_json(receipt))
            report["result"]="HTTP_ERROR"
            return finish()
        if not isinstance(raw,bytes) or len(raw)>MAX_BODY or key.encode("ascii") in raw:
            _write(folder,"receipt.json",_json(receipt))
            report["result"]="UNSAFE_OR_OVERSIZED_RESPONSE"
            return finish()
        receipt["raw_sha256"]=_sha(raw)
        receipt["raw_bytes"]=len(raw)
        _write(folder,"raw.json",raw)
        _write(folder,"receipt.json",_json(receipt))
        report.update(raw_sha256=_sha(raw),raw_bytes=len(raw))
        stage = "second_validation"
        require(sent<=received and received.timestamp()*1000>=plan["end_ms_exclusive"],
                "Invalid retrospective receipt")
        seconds = parse_rest(raw,plan["start_ms"],plan["end_ms_exclusive"],SECOND,symbol=symbol)
        stage = "rollup_comparison"
        derived = rollup(seconds)
        _write(folder,"derived-minute.json",_json(bar_rows(derived)))
        comparison = compare(derived,reference)
        report.update(result="PASS" if comparison["exact_agreement"] else "REVIEW",
                      second_bars=len(seconds),possible_second_intervals=plan["possible_seconds"],
                      omitted_second_intervals=plan["possible_seconds"]-len(seconds),
                      fractional_second_bars=sum(b.volume_micros%MICROS!=0 for b in seconds.values()),
                      derived_minute_bars=len(derived),reference_minute_bars=len(reference),
                      first_second_ms=min(seconds,default=None),last_second_ms=max(seconds,default=None),
                      **comparison)
    except Exception as exc:
        report.update(result="BLOCKED",stage=stage,error_type=type(exc).__name__)
    return finish()


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fetch",action="store_true")
    ap.add_argument("--ecfg",type=Path)
    args=ap.parse_args(argv)
    stage="reference_preflight"
    try:
        plan,reference=build_plan(ROOT,at=now())
        if not args.fetch:
            print(_json(dict(result="PLAN_ONLY",application_requests=0,**plan)).decode())
            return 0
        stage="credentials"
        require(args.ecfg is not None and args.ecfg.suffix.lower()==".ecfg"
                and args.ecfg.is_file(),"Existing encrypted configuration required")
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            password=getpass.getpass("Encrypted configuration password (hidden): ")
        try:
            key=read_massive_key(args.ecfg,password)
        finally:
            password=None
        stage="acquisition"
        try:
            result=run(ROOT/"output/massive-second-rollup-pilot",plan,reference,key)
        finally:
            key=None
        print(_json(result).decode())
        return 0 if result["result"]=="PASS" else 1
    except (Exception,KeyboardInterrupt) as exc:
        failure=dict(result="BLOCKED",stage=stage,error_type=type(exc).__name__)
        if stage!="acquisition":
            failure["application_requests"]=0
        print(_json(failure).decode())
        return 1


if __name__=="__main__":
    raise SystemExit(main())
