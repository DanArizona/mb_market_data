"""Offline sensitivity of existing range formulas and rolling-volume windows.

The comparison clock is acquisition completion for all inputs. This isolates
input differences, not production engine receipt-order/status parity.
No network, credential access, strategy decisions or journal writes.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

import probe_historical_polling_facsimile as f
from mb_market_data.indicator_core import calculate_price_ranges
from mb_market_data.quote_volume_indicators import QuoteCounterSample, _rolling_window

p,c=f.p,f.c
DELAYS=(0,1000,2000,5000)
MINUTE_DELAY=2000
ROLLING_SECONDS=60
NAMES=("range","pRange","nRange")
BASELINE=Path("output/historical-polling-facsimile-pilot/seven-symbol-cji0spwo/result.json")


def dt(t):
    return f.EPOCH+t*f.US


def read_fields(journal,day,symbol,rows,start,end):
    """Original quote receipt and OHL fields; never infer OH(L) from last prices."""
    with closing(sqlite3.connect(journal.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        raw=db.execute("""
            SELECT a.acquisition_id,q.response_received_at_utc,
                   q.regular_market_trade_time_ms,
                   q.quote_open_price,q.quote_high_price,q.quote_low_price
            FROM quote_observation q JOIN quote_acquisition a USING(acquisition_id)
            WHERE a.session_date=? AND q.symbol=?
        """,(str(day),symbol)).fetchall()
    by_id={r[0]:r[1:] for r in raw}
    p.require(len(by_id)==len(raw),"Duplicate actual observation identity")
    result={}
    for r in rows:
        aid=r["acquisition_id"]
        receipt,trade,o,h,l=by_id[aid]
        received=f.instant_us(receipt) if receipt is not None else None
        scheduled=f.instant_us(r["scheduled_at_utc"])
        eligible=(r["quote_status"]=="quote" and r["realtime"]==1
                  and start*1000<=scheduled<end*1000 and received is not None
                  and start*1000<=received<=r["t_us"] and received<end*1000)
        regular=(type(trade) is int and start<=trade<end and trade*1000<=r["t_us"])
        result[aid]=dict(eligible=eligible,regular_trade=regular,receipt_utc=receipt,
                         regular_trade_time_ms=trade,ohl=(o,h,l))
    return result


def range_values(ohl,t):
    if ohl is None:
        return dict.fromkeys(NAMES)
    vals=calculate_price_ranges(*ohl,through_utc=dt(t))
    return {name:r.value for name,r in zip(NAMES,vals)}


class Rolling:
    """Use the accepted window selection/decrease checks on exact integer units.

    All inputs here are microshares, including actual whole-share counters
    scaled by 1e6. The private helper operates on integer differences; do not
    publish its share-labeled IndicatorResult. Export explicit micros instead.
    Use the completion clock for both receipt and evaluation in this isolated
    experiment, not a replacement for the actual receipt-time indicator path.
    """
    def __init__(self,start,end):
        self.opening,self.closing=dt(start*1000),dt(end*1000)
        self.samples=[]

    def apply(self,r,value):
        instant=dt(r["t_us"])
        if value is not None:
            p.require(type(value) is int and value>=0,"Invalid comparison counter")
            self.samples.append(QuoteCounterSample(value,instant,instant,r["acquisition_id"],
                                 r["channel"],None,None,None))
            boundary=instant-timedelta(seconds=ROLLING_SECONDS)
            index=bisect_left(self.samples,boundary,key=lambda s:s.received_at_utc)
            if index:
                # Preserve the whole equal-timestamp predecessor group.
                keep=bisect_left(self.samples,self.samples[index-1].received_at_utc,
                                 key=lambda s:s.received_at_utc)
                if keep:
                    del self.samples[:keep]
        if not self.samples:
            return dict(status="waiting",mode="none",volume_micros=None,
                        reference_id=None,latest_id=None,span_seconds=None)
        w=_rolling_window(self.samples,instant=instant,opening=self.opening,
                          closing=self.closing,seconds=ROLLING_SECONDS,
                          latest_outcome_valid=value is not None)
        return dict(status=w.volume.status,mode=w.window_mode,volume_micros=w.volume.value,
                    reference_id=w.reference.acquisition_id if w.reference else None,
                    latest_id=w.latest.acquisition_id if w.latest else None,
                    span_seconds=w.actual_seconds)


def indicator_rows(seconds,minutes,rows,fields,*,start,end,delay):
    streams={name:Rolling(start,end) for name in ("actual","second_only","minute_reconciled")}
    ordered=sorted(seconds.items())
    i=0
    o=h=l=None
    modeled=f.simulate(seconds,minutes,rows,second_delay_ms=delay,minute_delay_ms=MINUTE_DELAY)
    for r in modeled:
        t=r["t_us"]
        # Accumulate actual OH(L) evidence of completed, modeled-visible bars,
        # not extrema of sampled last prices and never a future minute's range.
        while i<len(ordered) and (ordered[i][0]+p.SECOND+delay)*1000<=t:
            _,b=ordered[i]
            if o is None:
                o,h,l=b.open,b.high,b.low
            else:
                h,l=max(h,b.high),min(l,b.low)
            i+=1
        src=fields[r["acquisition_id"]]
        eligible=src["eligible"]
        actual_volume=r["actual_volume_micros"] if eligible else None
        # Identical observation selection across the three rolling streams.
        # Failed actual outcomes are not silently converted to zero volume.
        values=dict(actual=actual_volume,
                    second_only=r["second_reported_volume_micros"] if actual_volume is not None else None,
                    minute_reconciled=r["hybrid_reported_volume_micros"] if actual_volume is not None else None)
        rolling={name:streams[name].apply(r,value) for name,value in values.items()}
        actual_range=range_values(src["ohl"],t) if eligible and src["regular_trade"] else range_values(None,t)
        modeled_range=range_values(tuple(map(float,(o,h,l))),t) if o is not None else range_values(None,t)
        yield dict(t_us=t,acquisition_id=r["acquisition_id"],channel=r["channel"],
                   recorded_security_status=r["security_status"],rolling=rolling,
                   actual_range=actual_range,modeled_range=modeled_range,
                   actual_ohl=src["ohl"],actual_receipt_utc=src["receipt_utc"],
                   modeled_ohl=[str(x) for x in (o,h,l)] if o is not None else None,
                   model_price_age_us=r["model_price_age_us"],
                   cumulative_reconciliation_micros=r["cumulative_reconciliation_micros"])


def pair_stats(pairs):
    """Paired differences, never a sum interpreted as actual market volume."""
    delta=[b-a for a,b in pairs]
    positive=[abs(b-a)*100/a for a,b in pairs if a>0]
    return dict(compared=len(pairs),exact=sum(a==b for a,b in pairs),
                signed_mean=str(sum(delta)/Decimal(len(delta))) if delta else None,
                absolute_difference=f.describe([abs(x) for x in delta]),
                positive_reference_relative_difference_pct=f.describe(positive),
                actual_zero_model_positive=sum(a==0 and b>0 for a,b in pairs),
                actual_positive_model_zero=sum(a>0 and b==0 for a,b in pairs))


def metrics(rows):
    """Primary rolling metric excludes expanding, invalid and stale windows."""
    ranges={}
    for name in NAMES:
        pairs=[(Decimal(str(r["actual_range"][name])),Decimal(str(r["modeled_range"][name])))
               for r in rows if r["actual_range"][name] is not None and r["modeled_range"][name] is not None]
        ranges[name]=pair_stats(pairs)
    rolling={}
    for name in ("second_only","minute_reconciled"):
        pairs=[]
        rejected=Counter()
        for r in rows:
            a,b=(r["rolling"][k] for k in ("actual",name))
            if a["status"]!="ready" or b["status"]!="ready":
                rejected[f'status:{a["status"]}/{b["status"]}']+=1
                continue
            if a["mode"]!="rolling" or b["mode"]!="rolling":
                rejected["not_full_window"]+=1
                continue
            if (a["reference_id"],a["latest_id"])!=(b["reference_id"],b["latest_id"]):
                rejected["different_window"]+=1
                continue
            pairs.append((Decimal(a["volume_micros"])/p.MICROS,
                          Decimal(b["volume_micros"])/p.MICROS))
        rolling[name]=dict(**pair_stats(pairs),excluded=dict(rejected))
    return dict(observations=len(rows),range_percent_point_differences=ranges,
                rolling_share_differences=rolling)


def prepare(root,data_root):
    baseline=f.read_json(Path(root)/BASELINE)
    p.require(baseline["result"]=="COMPARISONS_COMPLETE"
              and baseline["second_delay_ms"]==baseline["minute_delay_ms"]==2000
              and set(baseline["inputs"])==set(f.EVIDENCE),
              "Unexpected baseline facsimile identity")
    mp,mr=p.build_plan(root,at=p.now())
    plans,refs,_=c.build_plans(root,at=p.now(),expected_sha=f.FLAT4)
    plans=[mp]+plans
    refs=dict(refs,MSFT=mr)
    contexts={}
    inputs={}
    journals={}
    for plan in plans:
        s=plan["symbol"]
        day=date.fromisoformat(plan["session_date"])
        start,end=plan["start_ms"],plan["end_ms_exclusive"]
        seconds,proof=f.load_bundle(root,plan,refs[s],*f.EVIDENCE[s])
        if day not in journals:
            journals[day]=f.finished_journal(data_root,day,plan)
        journal,jproof=journals[day]
        rows=f.observations(journal,day,s,start,end)
        fingerprint=p._sha(json.dumps(rows,default=str,sort_keys=True,allow_nan=False).encode())
        original=baseline["inputs"][s]
        p.require(fingerprint==original["selected_observations_sha256"]
                  and proof==original["massive"] and jproof==original["schwab"],
                  "Input selection differs from accepted facsimile baseline")
        fields=read_fields(journal,day,s,rows,start,end)
        contexts[s]=(plan,seconds,refs[s],rows,fields)
        inputs[s]=dict(session_date=str(day),observations=len(rows),
                       selected_observations_sha256=fingerprint,
                       additional_quote_fields_sha256=p._sha(p._json(fields)),
                       eligible_counter_observations=sum(fields[r["acquisition_id"]]["eligible"] and r["actual_volume_micros"] is not None for r in rows),
                       eligible_ohl_observations=sum(fields[r["acquisition_id"]]["eligible"]
                           and fields[r["acquisition_id"]]["regular_trade"]
                           and range_values(fields[r["acquisition_id"]]["ohl"],r["t_us"])["range"] is not None
                           for r in rows),
                       massive=proof,schwab=jproof)
    return contexts,inputs


def compact(symbol,delay,m):
    normal=m["normal"]
    v=normal["rolling_share_differences"]
    r=normal["range_percent_point_differences"]["range"]
    return dict(symbol=symbol,delay_ms=delay,normal_observations=normal["observations"],
                range_pairs=r["compared"],range_mean_abs_pp=r["absolute_difference"]["mean"],
                range_p95_abs_pp=r["absolute_difference"]["p95"],
                second_pairs=v["second_only"]["compared"],
                second_mean_abs_shares=v["second_only"]["absolute_difference"]["mean"],
                second_positive_ref_mean_abs_pct=v["second_only"]["positive_reference_relative_difference_pct"]["mean"],
                reconciled_pairs=v["minute_reconciled"]["compared"],
                reconciled_mean_abs_shares=v["minute_reconciled"]["absolute_difference"]["mean"],
                reconciled_positive_ref_mean_abs_pct=v["minute_reconciled"]["positive_reference_relative_difference_pct"]["mean"])


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--market-data-root",type=Path,required=True)
    ap.add_argument("--run",action="store_true")
    args=ap.parse_args(argv)
    output=(p.ROOT/"output"/"indicator-sensitivity-pilot").resolve()
    data=args.market_data_root.resolve()
    p.require(not output.is_relative_to(data) and not data.is_relative_to(output),
              "Research output must be outside production data root")
    contexts,inputs=prepare(p.ROOT,data)
    report=dict(result="PLAN_ONLY",provider_requests=0,production_changes=False,
                second_delays_ms=list(DELAYS),minute_delay_ms=MINUTE_DELAY,
                rolling_seconds=ROLLING_SECONDS,clock="common actual acquisition completion",
                inputs=inputs,normalized_indicator_1_qualified=False,
                production_indicator_replay_qualified=False)
    if not args.run:
        print(p._json(report).decode())
        return 0
    output.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix="seven-symbol-",dir=output))
    p._write(folder,"plan.json",p._json(report))
    all_metrics={}
    compact_rows=[]
    for s,(plan,seconds,minutes,rows,fields) in contexts.items():
        for delay in DELAYS:
            print(f"{s}: modeled second delay {delay} ms",file=sys.stderr,flush=True)
            model=list(indicator_rows(seconds,minutes,rows,fields,start=plan["start_ms"],
                                      end=plan["end_ms_exclusive"],delay=delay))
            encoded="".join(json.dumps(r,sort_keys=True,allow_nan=False)+"\n" for r in model).encode()
            name=f"{s}-{delay}"
            p._write(folder,name+".jsonl",encoded)
            m=dict(all=metrics(model),
                   normal=metrics([r for r in model if r["recorded_security_status"]=="Normal"]),
                   halted=metrics([r for r in model if r["recorded_security_status"]=="Halted"]),
                   rows_sha256=p._sha(encoded))
            all_metrics[name]=m
            compact_rows.append(compact(s,delay,m))
    report.update(result="COMPARISONS_COMPLETE",metrics=all_metrics,
                  evidence_folder=str(folder),comparison_count=len(compact_rows))
    p._write(folder,"result.json",p._json(report))
    print(json.dumps(dict(result=report["result"],evidence_folder=str(folder),
                          comparison_count=len(compact_rows),provider_requests=0,
                          production_changes=False)))
    for row in compact_rows:
        print(json.dumps(row,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
