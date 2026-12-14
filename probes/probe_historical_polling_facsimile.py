"""Offline seven-symbol historical polling facsimile, at actual Schwab acquisition times.

Default: verify exact retained inputs and inventory actual observations.
--run: write a new research bundle. No network, credentials, journal writes,
trade execution, or fabricated bid/ask/status. Model delays, not live receipts.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile

import probe_massive_second_rollup as p
import probe_massive_second_cohort as c
from mb_market_data.overlay_session_catalog import inspect_session
from mb_market_data.indicator_session import load_indicator_session_bounds

EPOCH = datetime(1970,1,1,tzinfo=timezone.utc)
MS = timedelta(milliseconds=1)
US = timedelta(microseconds=1)
FLAT4 = "f154fb018be73af98f0e0cb2b0423cb34cec6b0b17b300c6652015fcbef04a5e"
# Pin the operator-qualified acquisition folders and raw digests.
EVIDENCE = {
    "MSFT": ("massive-second-rollup-pilot/2026-12-09-MSFT-b55tgsz4",
             "96142aaad36f3e44453fe316be8d218417da0fd5bf5595d3ebbce5bda491da44"),
    "GOVX": ("massive-second-cohort-pilot/2026-12-04-GOVX-6rfa9syx",
             "9e4e05e84c24846e6ac12dd2faf32d0854bdc23590808745dffacd59695ead2b"),
    "GSIW": ("massive-second-cohort-pilot/2026-12-04-GSIW-gwffjbbt",
             "9c996bed0ec976111d793c8402ecd0a357e4103b2e698e62d5d5a575cd545b33"),
    "AGXI": ("massive-second-cohort-pilot/2026-12-04-AGXI-uqmrmsa0",
             "9c17685a442a82028db40c0d7e3f00d1c5938c561ec42638364174c8ec69cf1d"),
    "NTHI": ("massive-second-cohort-pilot/2026-12-04-NTHI-axcg6nle",
             "08e45a913a686be5cda1101bc754f78d0b0dbcbb147012639031a1dcbed6cef3"),
    "JAGX": ("massive-second-cohort-pilot/2026-12-04-JAGX-b6449990",
             "a9c1e90d274a522417483dd93730d3725aa8d01425639e0a14ea02fc9439a88f"),
    "NCI": ("massive-second-cohort-pilot/2026-12-04-NCI-8xl1zu38",
             "33223ac95e2d75a0cef90e87b246611c7601cd63ed5bec0bd0721460b6a71133"),
}


def instant_us(text):
    return (p._utc(datetime.fromisoformat(text))-EPOCH)//US


def iso_us(t):
    return (EPOCH+t*US).isoformat()


def read_json(path):
    return json.loads(path.read_bytes())


def load_bundle(root, plan, reference, relative, digest):
    folder = Path(root)/"output"/relative
    raw = (folder/"raw.json").read_bytes()
    saved = read_json(folder/"plan.json")
    receipt = read_json(folder/"receipt.json")
    result = read_json(folder/"result.json")
    p.require(saved==plan and all(receipt.get(k)==v for k,v in plan.items()),
              "Retained request or reference plan differs")
    p.require(p._sha(raw)==digest==receipt["raw_sha256"]==result["raw_sha256"]
              and receipt["raw_bytes"]==len(raw) and receipt["http_status"]==200
              and result["http_status"]==200 and result["result"] in ("PASS","REVIEW")
              and result["symbol"]==plan["symbol"] and result["session_date"]==plan["session_date"],
              "Retained response identity or digest mismatch")
    sent=instant_us(receipt["started_at_utc"])
    received=instant_us(receipt["received_at_utc"])
    p.require(plan["end_ms_exclusive"]*1000<=sent<=received
              and receipt["received_at_utc"]==result["received_at_utc"],
              "Invalid retrospective receipt")
    p.require(read_json(folder/"reference-minute.json")==p.bar_rows(reference),
              "Retained reference minute rows differ")
    seconds=p.parse_rest(raw,plan["start_ms"],plan["end_ms_exclusive"],p.SECOND,
                         symbol=plan["symbol"])
    derived=p.rollup(seconds)
    p.require(len(seconds)==result["second_bars"] and
              read_json(folder/"derived-minute.json")==p.bar_rows(derived),
              "Retained rollup differs")
    comparison=p.compare(derived,reference)
    p.require(all(result.get(k)==v for k,v in comparison.items()),
              "Retained comparison differs")
    return seconds,dict(evidence_folder=str(folder.resolve()),raw_sha256=digest,
                        receipt_sha256=p._sha((folder/"receipt.json").read_bytes()),
                        actual_received_at_utc=receipt["received_at_utc"],
                        reference=plan["reference"],second_bars=len(seconds),
                        native_minute_bars=len(reference))


def finished_journal(data_root,day,plan):
    """Use existing identity gate plus inactive, finished controller evidence."""
    matched=inspect_session(data_root,day)
    path=Path(matched.plan_path)
    status=read_json(path.parent/"status.json")
    owner=read_json(path.parent/"owner.json")
    workers=status.get("workers",{})
    p.require(status.get("phase") in ("FINISHED","FINISHED_WITH_FINDINGS")
              and status.get("final_status") is True and workers
              and all(w.get("exit_code") is not None for w in workers.values())
              and owner.get("active") is False and owner.get("pid")==status.get("pid"),
              "Require inactive finished daily session")
    journal=Path(matched.journal_path).resolve()
    bounds=load_indicator_session_bounds(journal,day)
    p.require(bounds is not None and tuple(map(p._ms,bounds))==
              (plan["start_ms"],plan["end_ms_exclusive"]),"Journal schedule differs")
    return journal,dict(journal=str(journal),controller_phase=status["phase"],
                        plan_sha256=p._sha(path.read_bytes()),
                        status_sha256=p._sha((path.parent/"status.json").read_bytes()),
                        owner_sha256=p._sha((path.parent/"owner.json").read_bytes()))


def number(value):
    if type(value) not in (float,int):
        return None
    d=Decimal(str(value))
    return d if d.is_finite() and d>0 else None


def observations(journal,day,symbol,start,end):
    """Read actual per-symbol outcomes, including invalid/missing outcomes."""
    with closing(sqlite3.connect(journal.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        rows=db.execute("""
            SELECT a.acquisition_id,a.channel,a.channel_revision,
                   a.scheduled_at_utc,a.completed_at_utc,q.status,q.realtime,
                   q.quote_last_price,q.quote_total_volume,q.quote_trade_time_ms,
                   q.quote_security_status
            FROM quote_observation q JOIN quote_acquisition a USING(acquisition_id)
            WHERE a.session_date=? AND q.symbol=?
            ORDER BY a.completed_at_utc,a.channel,a.acquisition_id
        """,(str(day),symbol)).fetchall()
    result=[]
    for aid,channel,revision,scheduled,completed,status,realtime,price,volume,trade,security in rows:
        t=instant_us(completed)
        if not start*1000<=t<end*1000:
            continue
        valid=status=="quote" and realtime==1
        result.append(dict(t_us=t,acquisition_id=aid,channel=channel,channel_revision=revision,
                           scheduled_at_utc=scheduled,completed_at_utc=completed,
                           quote_status=status,realtime=realtime,security_status=security,
                           actual_price=number(price) if valid else None,
                           actual_volume_micros=volume*p.MICROS
                               if valid and type(volume) is int and volume>=0 else None,
                           actual_trade_time_ms=trade if valid and type(trade) is int and trade>0 else None))
    return sorted(result,key=lambda r:(r["t_us"],r["channel"],r["acquisition_id"]))


def inventory(rows):
    valid=[r for r in rows if r["actual_price"] is not None]
    return dict(observations=len(rows),valid_realtime_prices=len(valid),
                valid_realtime_volumes=sum(r["actual_volume_micros"] is not None for r in rows),
                channels=dict(Counter(r["channel"] for r in rows)),
                quote_status_counts=dict(Counter(str(r["quote_status"]) for r in rows)),
                first_observation_utc=rows[0]["completed_at_utc"] if rows else None,
                last_observation_utc=rows[-1]["completed_at_utc"] if rows else None)


def simulate(seconds,minutes,rows,*,second_delay_ms,minute_delay_ms):
    """Single causal event pass. Native minute receipt replaces that minute's
    incorporated seconds; late seconds cannot double count reconciled volume.
    Unknown omitted intervals are not asserted to be zero actual trades.
    """
    for delay in (second_delay_ms,minute_delay_ms):
        p.require(type(delay) is int and 0<=delay<=60000,"Delay must be 0..60000 ms")
    events=sorted([((t+p.SECOND+second_delay_ms)*1000,0,t,b) for t,b in seconds.items()]
                 +[((t+p.MINUTE+minute_delay_ms)*1000,1,t,b) for t,b in minutes.items()])
    i=0
    second_total=hybrid_total=reconciliation_total=0
    provisional=defaultdict(int)
    reconciled=set()
    last=None
    previous=None
    for r in rows:
        t=r["t_us"]
        p.require(previous is None or t>=previous,"Observation order moved backwards")
        previous=t
        while i<len(events) and events[i][0]<=t:
            _,kind,stamp,b=events[i]
            if kind==0:
                second_total+=b.volume_micros
                minute=stamp//p.MINUTE*p.MINUTE
                if minute not in reconciled:
                    provisional[minute]+=b.volume_micros
                    hybrid_total+=b.volume_micros
                last=(stamp,b.close)
            else:
                adjustment=b.volume_micros-provisional.pop(stamp,0)
                hybrid_total+=adjustment
                reconciliation_total+=adjustment
                reconciled.add(stamp)
            i+=1
        model_price=last[1] if last else None
        age=t-(last[0]+p.SECOND)*1000 if last else None
        actual_age=t-r["actual_trade_time_ms"]*1000 if r["actual_trade_time_ms"] else None
        # Keep price information separate from volume and recorded security status.
        yield dict(r,model_price=model_price,model_price_age_us=age,
                   model_price_bar_start_ms=last[0] if last else None,
                   actual_trade_age_us=actual_age if actual_age is not None and actual_age>=0 else None,
                   second_reported_volume_micros=second_total,
                   hybrid_reported_volume_micros=hybrid_total,
                   cumulative_reconciliation_micros=reconciliation_total,
                   native_minutes_incorporated=len(reconciled))


def describe(values):
    if not values:
        return dict(count=0,mean=None,median=None,p95=None,max=None)
    v=sorted(values)
    n=len(v)
    return dict(count=n,mean=str(sum(v)/Decimal(n)),
                median=str((Decimal(v[(n-1)//2])+Decimal(v[n//2]))/2),
                p95=str(v[(95*n+99)//100-1]),max=str(v[-1]))


def price_metrics(rows):
    valid=[r for r in rows if r["actual_price"] is not None and r["model_price"] is not None]
    errors=[abs(r["actual_price"]-r["model_price"]) for r in valid]
    bps=[abs(r["actual_price"]-r["model_price"])*10000/r["actual_price"] for r in valid]
    return dict(actual_prices=sum(r["actual_price"] is not None for r in rows),
                compared=len(valid),exact=sum(e==0 for e in errors),
                absolute_price_error=describe(errors),absolute_error_bps=describe(bps),
                modeled_age_seconds=describe([Decimal(r["model_price_age_us"])/1000000 for r in valid]),
                actual_trade_age_seconds=describe([Decimal(r["actual_trade_age_us"])/1000000 for r in valid
                                                  if r["actual_trade_age_us"] is not None]))


def volume_metrics(rows):
    """Consecutive valid observations within one actual channel.
    Invalid outcomes break pairs; skip actual counter resets and equal-time
    pairs. Compare deltas, never absolute cross-provider cumulative totals.
    """
    previous=None
    changes=[]
    resets=invalid=equal_time=0
    for r in rows:
        if r["actual_volume_micros"] is None:
            invalid+=1
            previous=None
            continue
        if previous is not None:
            delta=r["actual_volume_micros"]-previous["actual_volume_micros"]
            if r["t_us"]==previous["t_us"]:
                equal_time+=1
            elif delta<0:
                resets+=1
            else:
                changes.append((delta,
                    r["second_reported_volume_micros"]-previous["second_reported_volume_micros"],
                    r["hybrid_reported_volume_micros"]-previous["hybrid_reported_volume_micros"]))
        previous=r
    actual=sum(v[0] for v in changes)
    def model(i):
        total=sum(v[i] for v in changes)
        return dict(sum_pair_delta_shares=p.shares(total),
                    exact_delta_pairs=sum(v[i]==v[0] for v in changes),
                    negative_delta_pairs=sum(v[i]<0 for v in changes),
                    total_delta_difference_shares=p.shares(total-actual),
                    absolute_delta_error_shares=describe([Decimal(abs(v[i]-v[0]))/p.MICROS for v in changes]))
    return dict(pairs=len(changes),actual_counter_decreases=resets,invalid_observations=invalid,
                equal_time_pairs=equal_time,actual_sum_pair_delta_shares=p.shares(actual),
                second_only=model(1),minute_reconciled=model(2))


def evaluate(rows):
    channels=sorted({r["channel"] for r in rows})
    statuses=sorted({str(r["security_status"]) for r in rows})
    return dict(inventory=inventory(rows),price=price_metrics(rows),
                price_by_recorded_security_status={s:price_metrics([r for r in rows if str(r["security_status"])==s])
                                                   for s in statuses},
                by_channel={ch:dict(price=price_metrics(rr),volume=volume_metrics(rr))
                            for ch in channels for rr in ([r for r in rows if r["channel"]==ch],)},
                first_modeled_price_utc=next((r["completed_at_utc"] for r in rows if r["model_price"] is not None),None))


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--market-data-root",type=Path,required=True)
    ap.add_argument("--second-delay-ms",type=int,default=2000)
    ap.add_argument("--minute-delay-ms",type=int,default=2000)
    ap.add_argument("--run",action="store_true",help="Write a unique offline research bundle")
    args=ap.parse_args(argv)
    for delay in (args.second_delay_ms,args.minute_delay_ms):
        p.require(0<=delay<=60000,"Delay must be 0..60000 ms")
    output=(p.ROOT/"output"/"historical-polling-facsimile-pilot").resolve()
    data_root=args.market_data_root.resolve()
    p.require(not output.is_relative_to(data_root) and not data_root.is_relative_to(output),
              "Research output must be separate from production data")
    mplan,mref=p.build_plan(p.ROOT,at=p.now())
    plans,refs,_=c.build_plans(p.ROOT,at=p.now(),expected_sha=FLAT4)
    plans=[mplan]+plans
    refs=dict(refs,MSFT=mref)
    contexts={}
    inputs={}
    journals={}
    for plan in plans:
        s=plan["symbol"]
        day=date.fromisoformat(plan["session_date"])
        reference=refs[s]
        seconds,proof=load_bundle(p.ROOT,plan,reference,*EVIDENCE[s])
        if day not in journals:
            journals[day]=finished_journal(data_root,day,plan)
        journal,jproof=journals[day]
        rows=observations(journal,day,s,plan["start_ms"],plan["end_ms_exclusive"])
        contexts[s]=(seconds,reference,rows)
        selected_bytes=json.dumps(rows,default=str,sort_keys=True,allow_nan=False).encode("utf-8")
        inputs[s]=dict(session_date=str(day),massive=proof,schwab=jproof,inventory=inventory(rows),
                       selected_observations_sha256=p._sha(selected_bytes))
    report=dict(result="PLAN_ONLY",provider_requests=0,production_changes=False,
                timing_policy="modeled interval end plus delay, actual acquisition completion sampling",
                volume_policy="reported regular-session volume only; compare within-channel deltas",
                second_delay_ms=args.second_delay_ms,minute_delay_ms=args.minute_delay_ms,inputs=inputs)
    if args.run:
        output.mkdir(parents=True,exist_ok=True)
        folder=Path(tempfile.mkdtemp(prefix="seven-symbol-",dir=output))
        p._write(folder,"plan.json",p._json(report))
        metrics={}
        for s,(seconds,reference,rows) in contexts.items():
            model=list(simulate(seconds,reference,rows,second_delay_ms=args.second_delay_ms,
                                minute_delay_ms=args.minute_delay_ms))
            # Retain actual values and modeled values with exact decimal strings.
            encoded=(json.dumps(r,default=str,sort_keys=True,allow_nan=False)+"\n" for r in model)
            p._write(folder,s+".jsonl","".join(encoded).encode("utf-8"))
            metrics[s]=evaluate(model)
        report.update(result="COMPARISONS_COMPLETE",metrics=metrics,evidence_folder=str(folder))
        p._write(folder,"result.json",p._json(report))
    print(p._json(report).decode())
    return 0


if __name__=="__main__":
    raise SystemExit(main())
