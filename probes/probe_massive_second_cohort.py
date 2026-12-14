"""Bounded December 4, 2026 six-symbol second-to-minute research pilot.

Plan-only by default. A single local flat-file read and explicit digest pin
precede a maximum of six one-session GETs. Preserve sparse data, both source
bases, and discrepancies. Never generate synthetic observations here.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
import csv
import getpass
import gzip
import io
from pathlib import Path
import sys
import time
import warnings

import probe_massive_second_rollup as p

DAY = date(2026,12,4)
COHORT = ("GOVX","GSIW","AGXI","NTHI","JAGX","NCI")
FLAT_PATH = Path("output/massive-flat-file-pilot/2026/12/2026-12-04.csv.gz")
OUTPUT_PATH = Path("output/massive-second-cohort-pilot")
HEADER = ("ticker","volume","open","close","high","low","window_start","transactions")
PAUSE_SECONDS = 2.0


def validate_symbols(symbols):
    symbols = tuple(symbols)
    p.require(bool(symbols) and len(set(symbols))==len(symbols)
              and all(s in COHORT for s in symbols), "Choose distinct symbols from fixed cohort")
    return symbols


def read_flat(raw, start, end, symbols):
    symbols = validate_symbols(symbols)
    result = {s:{} for s in symbols}
    with gzip.open(io.BytesIO(raw),"rt",encoding="utf-8-sig",newline="") as f:
        rows = csv.DictReader(f)
        p.require(tuple(rows.fieldnames or ())==HEADER, "Unexpected flat-file schema")
        for row in rows:
            if row["ticker"] not in result:
                continue
            ns = int(row["window_start"])
            if not start*1_000_000 <= ns < end*1_000_000:
                continue
            p.require(ns%(p.MINUTE*1_000_000)==0,"Unaligned minute timestamp")
            bars = result[row["ticker"]]
            t = ns//1_000_000
            p.require(t not in bars,"Duplicate flat-file minute")
            bars[t] = p.make_bar(*(row[k] for k in ("open","high","low","close","volume")),
                                 int(row["transactions"]) if row["transactions"] else None)
    return result


def build_plans(root, symbols=COHORT, *, at, expected_sha=None):
    symbols = validate_symbols(symbols)
    session = p.load_history_calendar(DAY).target
    p.require(session.day==DAY and DAY < p._utc(at).astimezone(p.ET).date(),
              "Earlier completed session required")
    start,end = p._ms(session.opens_at),p._ms(session.closes_at)
    p.require((end-start)//p.SECOND==23400 and start%p.MINUTE==end%p.MINUTE==0,
              "Unexpected regular-session schedule")
    raw = (Path(root)/FLAT_PATH).read_bytes()
    digest = p._sha(raw)
    if expected_sha is not None:
        p.require(digest==expected_sha,"Flat-file digest differs from reviewed plan")
    refs = read_flat(raw,start,end,symbols)
    plans = []
    for s in symbols:
        bars = refs[s]
        reference = dict(flat_file=str(FLAT_PATH),flat_file_sha256=digest,
                         basis="Massive native minute flat-file, as returned",
                         reference_minute_bars=len(bars),
                         omitted_minute_intervals=(end-start)//p.MINUTE-len(bars),
                         reference_volume_shares=p.shares(sum(b.volume_micros for b in bars.values())),
                         transaction_counts_available=sum(b.transactions is not None for b in bars.values()),
                         reference_empty=not bool(bars))
        plans.append(dict(symbol=s,session_date=str(DAY),provider="Massive",host=p.HOST,
                          adjusted=False,limit=p.LIMIT,interval_seconds=1,
                          start_ms=start,end_ms_exclusive=end,
                          regular_open_utc=p._utc(session.opens_at).isoformat(),
                          regular_close_utc=p._utc(session.closes_at).isoformat(),
                          possible_seconds=(end-start)//p.SECOND,
                          path=f"/v2/aggs/ticker/{s}/range/1/second/{start}/{end-1}?adjusted=false&sort=asc&limit={p.LIMIT}",
                          reference=reference))
    return plans, refs, digest


def diagnostics(seconds, reference):
    derived = p.rollup(seconds)
    counts = Counter(t//p.MINUTE*p.MINUTE for t in seconds)
    common = sorted(derived.keys() & reference.keys())
    groups = {label:[] for label in ("0 omitted","1-5 omitted","6-15 omitted","16+ omitted")}
    rows = []
    for t in common:
        a,b = derived[t],reference[t]
        missing = 60-counts[t]
        td = b.transactions-a.transactions if a.transactions is not None and b.transactions is not None else None
        row = dict(start_ms=t,omitted_seconds=missing,
                   volume_deficit_micros=b.volume_micros-a.volume_micros,
                   reference_volume_micros=b.volume_micros,transaction_deficit=td)
        rows.append(row)
        label = "0 omitted" if missing==0 else "1-5 omitted" if missing<=5 else "6-15 omitted" if missing<=15 else "16+ omitted"
        groups[label].append(row)

    def describe(v):
        volume = sum(r["reference_volume_micros"] for r in v)
        deficit = sum(r["volume_deficit_micros"] for r in v)
        return dict(minutes=len(v),
                    exact_volume_matches=sum(r["volume_deficit_micros"]==0 for r in v),
                    volume_deficit_minutes=sum(r["volume_deficit_micros"]>0 for r in v),
                    volume_surplus_minutes=sum(r["volume_deficit_micros"]<0 for r in v),
                    exact_transaction_matches=sum(r["transaction_deficit"]==0 for r in v),
                    transaction_deficit_minutes=sum(r["transaction_deficit"] is not None and r["transaction_deficit"]>0 for r in v),
                    transaction_surplus_minutes=sum(r["transaction_deficit"] is not None and r["transaction_deficit"]<0 for r in v),
                    unknown_transaction_minutes=sum(r["transaction_deficit"] is None for r in v),
                    volume_deficit_shares=p.shares(deficit),
                    volume_deficit_pct=str(Decimal(100)*deficit/volume) if volume else None)

    comparison = p.compare(derived,reference)
    return dict(matched_minute_diagnostics=describe(rows),
                groups={k:describe(v) for k,v in groups.items()},
                largest_matched_volume_deficits=sorted(rows,key=lambda r:r["volume_deficit_micros"],reverse=True)[:5],
                derived_only_minutes=comparison["derived_only_minutes"],
                reference_only_minutes=comparison["reference_only_minutes"],
                empty_both=not derived and not reference,
                second_volume_basis="sum of returned second bars; omitted intervals unknown",
                minute_volume_basis="native minute flat-file; omitted intervals unknown")


def run_batch(root, plans, refs, key, *, runner=p.run, pause=time.sleep):
    symbols = validate_symbols(plan["symbol"] for plan in plans)
    p.require(set(symbols)==set(refs),"Reference roster mismatch")
    p._validate_api_key(key)
    results=[]
    for i,plan in enumerate(plans):
        if i:
            pause(PAUSE_SECONDS)
        s=plan["symbol"]
        print(f"Request {i+1}/{len(plans)}: {s}",file=sys.stderr,flush=True)
        result=runner(root,plan,refs[s],key,day=DAY,symbol=s)
        summary={k:result[k] for k in ("symbol","session_date","result","application_requests",
                                      "evidence_folder","production_changes")}
        for k in ("http_status","stage","error_type","raw_bytes","raw_sha256",
                  "received_at_utc","second_bars","omitted_second_intervals",
                  "derived_minute_bars","reference_minute_bars","matched_minutes",
                  "derived_total_volume_shares","reference_total_volume_shares",
                  "total_volume_difference_shares","fractional_second_bars","fields"):
            if k in result:
                summary[k]=result[k]
        if result["result"] in ("PASS","REVIEW"):
            folder=Path(result["evidence_folder"])
            raw=(folder/"raw.json").read_bytes()
            p.require(p._sha(raw)==result["raw_sha256"],"Retained second response digest mismatch")
            seconds=p.parse_rest(raw,plan["start_ms"],plan["end_ms_exclusive"],p.SECOND,symbol=s)
            diagnostic=diagnostics(seconds,refs[s])
            p._write(folder,"diagnostic.json",p._json(diagnostic))
            summary["data_disposition"]="NO_DATA_BOTH" if diagnostic["empty_both"] else result["result"]
            # Detailed mismatches remain in the per-symbol evidence folder;
            # keep the console suitable for reviewing all six symbols.
            summary["fields"]={name:{k:v for k,v in field.items() if k!="mismatch_samples"}
                               for name,field in summary["fields"].items()}
            summary["diagnostics"]={k:diagnostic[k] for k in
                                    ("matched_minute_diagnostics","groups","empty_both")}
            summary["derived_only_minute_count"]=len(diagnostic["derived_only_minutes"])
            summary["reference_only_minute_count"]=len(diagnostic["reference_only_minutes"])
        results.append(summary)
        if result["result"] not in ("PASS","REVIEW"):
            break  # no automatic retry or continuation after invalid/failed acquisition
    processed=[r["symbol"] for r in results]
    completed=[r["symbol"] for r in results if r["result"] in ("PASS","REVIEW")]
    return dict(result="COMPARISONS_COMPLETE" if len(completed)==len(symbols) else "STOPPED",
                application_requests=sum(r["application_requests"] for r in results),
                completed_symbols=completed,unattempted_symbols=[s for s in symbols if s not in processed],
                cross_resolution_equivalence_all=bool(results) and len(completed)==len(symbols)
                    and all(r["result"]=="PASS" for r in results),
                production_changes=False,results=results)


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols",nargs="+",default=COHORT,choices=COHORT)
    ap.add_argument("--expected-flat-sha")
    ap.add_argument("--ecfg",type=Path)
    ap.add_argument("--fetch",action="store_true")
    args=ap.parse_args(argv)
    stage="reference_preflight"
    try:
        if args.fetch:
            p.require(args.expected_flat_sha is not None and len(args.expected_flat_sha)==64
                      and all(c in "0123456789abcdef" for c in args.expected_flat_sha),
                      "Fetch requires the reviewed flat-file SHA-256")
        plans,refs,digest=build_plans(p.ROOT,args.symbols,at=p.now(),expected_sha=args.expected_flat_sha)
        if not args.fetch:
            print(p._json(dict(result="PLAN_ONLY",application_requests=0,planned_requests=len(plans),
                               flat_file_sha256=digest,session_date=str(DAY),plans=plans)).decode())
            return 0
        stage="credentials"
        p.require(args.ecfg is not None and args.ecfg.suffix.lower()==".ecfg" and args.ecfg.is_file(),
                  "Existing encrypted configuration required")
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            password=getpass.getpass("Encrypted configuration password (hidden): ")
        try:
            key=p.read_massive_key(args.ecfg,password)
        finally:
            password=None
        stage="batch_acquisition"
        try:
            result=run_batch(p.ROOT/OUTPUT_PATH,plans,refs,key)
        finally:
            key=None
        print(p._json(result).decode())
        return 0 if result["result"]=="COMPARISONS_COMPLETE" else 1
    except (Exception,KeyboardInterrupt) as exc:
        failure=dict(result="BLOCKED",stage=stage,error_type=type(exc).__name__)
        if stage!="batch_acquisition":
            failure["application_requests"]=0
        # Do not display arbitrary credential-adjacent exception strings.
        print(p._json(failure).decode())
        return 1


if __name__=="__main__":
    raise SystemExit(main())
