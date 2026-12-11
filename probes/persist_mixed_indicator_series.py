"""Read-only retrospective Schwab quote / Massive candle integration pilot.

Use completed pilot evidence, rebuild it from the retained raw responses,
and attach two normal immutable indicator generations to Historical Charts.
No provider, password, source DB writes, or live availability claim.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"src"),str(ROOT/"probes")]

from inspect_incremental_quote_engine import read_finished_plan, ReadOnlyStore
from persist_indicator_series import source_identity, implementation_identity
from persist_candle_indicator_series import check_readback, candle_implementation_identity, SCHEDULE
from probe_massive_rest_pilot import request_plan, _sha, _utc, _json
from probe_massive_history_pilot import plan_history
from mb_market_data.history_stats import HistoryRequest, SessionSpec
from mb_market_data.massive_minute_adapter import (
    MASSIVE_CANDLE_BASIS, CertifiedCoverage, MinuteLedger, parse_rest_snapshot, parse_rest_range,
)
from mb_market_data.normalized_history import prepare_normalized_history
from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, INITIAL_TARGETS, VOLUME_TARGETS, SUPPORTED_TARGETS,
)
from mb_market_data.indicator_series_store import IndicatorSeriesWriter, IndicatorSeriesReader, configuration, _us, _hash
from mb_market_data.indicator_candle_series import CandleSeriesWriter, candle_configuration
from mb_market_data.observation_overlay import ET, OHLCV_INTERVAL, sha256_file
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader, MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import HIERARCHY_SCHEMA_VERSION
from mb_market_data.overlay_stored_indicators import StoredIndicatorCatalog


def _read(folder,name):
    raw=(folder/name).read_bytes()
    return raw,json.loads(raw)


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _receipt(folder, name, plan, raw):
    proof,receipt=_read(folder,name)
    _check(all(receipt.get(k)==v for k,v in plan.items()),"Request identity mismatch")
    _check(receipt.get("http_status")==200 and receipt.get("raw_sha256")==_sha(raw),
           "HTTP receipt or raw digest mismatch")
    sent,received=(_utc(datetime.fromisoformat(receipt[k])) for k in ("started_at_utc","received_at_utc"))
    _check(sent<=received,"Receipt precedes request")
    return proof,sent,received


def load_session(folder, symbol, session):
    folder=Path(folder)
    _,result=_read(folder,"result.json")
    _,plan=_read(folder,"plan.json")
    raw=(folder/"raw.json").read_bytes()
    proof,sent,received=_receipt(folder,"receipt.json",plan,raw)
    _check(plan==request_plan(symbol,session,at=sent),"Wrong target session request")
    _check(result.get("result")=="PASS" and result.get("numeric_match") is True
           and result.get("raw_sha256")==_sha(raw),"Unqualified single-day pilot")
    start,end=(_utc(datetime.fromisoformat(plan[k])) for k in ("start_utc","end_utc"))
    batch=parse_rest_snapshot(raw,symbol=symbol,requested_start=start,requested_end=end,
                              received_at=received,limit=plan["limit"])
    ledger=MinuteLedger(symbol,session.day)
    ledger.apply(batch)
    coverage=CertifiedCoverage(symbol,session.day,start,end,received,_sha(proof))
    evidence=ledger.five_minute_evidence(coverage,observed_at=received)
    snapshot=evidence.to_indicator_input()
    _check((folder/"five-minute-manifest.json").read_bytes()==evidence.manifest
           and snapshot.source_id==result.get("source_id"),"Single-day manifest mismatch")
    return snapshot


def _session(row):
    return SessionSpec(date.fromisoformat(row["day"]),datetime.fromisoformat(row["opens_at"]),
                       datetime.fromisoformat(row["closes_at"]))


def load_reference(folder, symbol, session):
    folder=Path(folder)
    _,result=_read(folder,"result.json")
    _,plan=_read(folder,"plan.json")
    r=plan["request"]
    request=HistoryRequest(r["symbol"],_session(r["target"]),tuple(_session(s) for s in r["prior_sessions"]),
               calendar_version=r["calendar_version"],lookback_sessions=r["lookback_sessions"],
               provider=r["provider"],volume_basis=r["volume_basis"],definition_version=r["definition_version"])
    _check(request.symbol==symbol and request.target==session,"Reference target mismatch")
    _check(result.get("result")=="PASS" and result.get("historical_reference_prepared") is True,
           "Unqualified history pilot")
    sources={}
    previous=None
    for i,p in enumerate(plan["ranges"],1):
        raw=(folder/f"range-{i}-raw.json").read_bytes()
        proof,sent,received=_receipt(folder,f"range-{i}-receipt.json",p,raw)
        _check(len(plan["ranges"])==2 and list(plan_history(request,at=sent))==plan["ranges"],
               "Range plan mismatch")
        _check(previous is None or previous<=sent,"Range receipt order mismatch")
        previous=received
        _check(result["ranges"][i-1]["raw_sha256"]==_sha(raw),"Range result digest mismatch")
        batch=parse_rest_range(raw,symbol=symbol,requested_start=datetime.fromisoformat(p["start_utc"]),
                   requested_end=datetime.fromisoformat(p["end_utc"]),received_at=received,limit=p["limit"])
        for spec in request.prior_sessions[(i-1)*15:i*15]:
            ledger=MinuteLedger(symbol,spec.day)
            ledger.apply_rest_range_for_session(batch,start=spec.opens_at,end=spec.closes_at)
            coverage=CertifiedCoverage(symbol,spec.day,spec.opens_at,spec.closes_at,received,_sha(proof))
            evidence=ledger.five_minute_evidence(coverage,observed_at=received)
            _check((folder/f"{spec.day}-manifest.json").read_bytes()==evidence.manifest,"Prior manifest mismatch")
            sources[spec.day]=evidence.to_indicator_input()
    prepared=_utc(datetime.fromisoformat(result["prepared_at_utc"]))
    baseline=prepare_normalized_history(request,sources,prepared_at_utc=prepared)
    _,saved=_read(folder,"prepared-baseline.json")
    _check(len(sources)==30 and baseline.status=="ready" and baseline.to_dict()==saved
           and baseline.source_fingerprint==result.get("source_fingerprint")
           and baseline.request_key==result.get("request_key"),"Prepared reference does not match raw evidence")
    return baseline


def input_identity(snapshot,baseline):
    return {"quote_provider":"Schwab","candle_provider":snapshot.basis.provider,
            "volume_basis":snapshot.basis.volume_basis,"symbol":snapshot.symbol,
            "candle_source_id":snapshot.source_id,"candle_received_at_utc":snapshot.received_at_utc.isoformat(),
            "baseline":baseline.to_dict()}


def replay(events, *, engine, quote_writer, candle_writer, snapshot, baseline):
    """Single causal pass; selected quote samples, candle changes and boundaries."""
    symbol=snapshot.symbol
    identity=input_identity(snapshot,baseline)
    _check(engine.candle_basis==MASSIVE_CANDLE_BASIS and not engine.live_mode
           and tuple(engine.active_targets)==SUPPORTED_TARGETS
           and quote_writer.selected==candle_writer.selected=={symbol}
           and quote_writer.config["source_identity"].get("massive_inputs")==identity
           and candle_writer.config["source_identity"].get("massive_inputs")==identity,
           "Mixed replay configuration mismatch")
    installed=False
    counts=Counter()
    expected=[]
    quote_expected={t:[] for t in INITIAL_TARGETS}
    boundary=engine.opening+OHLCV_INTERVAL

    def select(value, targets):
        return replace(value,results={t:value.results[t] for t in targets})

    def publish_boundary(instant):
        counts["boundary_events"]+=1
        values=(select(engine.evaluate(symbol,at=instant),VOLUME_TARGETS),) if installed else ()
        candle_writer.append(event_id=f"boundary:{_us(instant)}",kind="boundary",at=instant,
                   source_hash=_hash((SCHEDULE,_us(instant))),snapshots=values)
        expected.append((instant,{v.symbol:{t:(v.results[t],str(v.tier)) for t in VOLUME_TARGETS}
                                  for v in values}))

    for event in events:
        instant=event.available_at_utc
        while boundary<=engine.closing and boundary<instant:
            publish_boundary(boundary)
            boundary+=OHLCV_INTERVAL
        affected=engine.apply(event)
        counts["source_events"]+=1
        if isinstance(event,MembershipRevisionEvent):
            counts["membership_events"]+=1
            source,kind=event.revision,"membership"
            if not installed and symbol in engine.tracked_symbols:
                engine.update_candle_input(symbol,snapshot)
                engine.update_history_reference(symbol,baseline)
                installed=True
        elif isinstance(event,QuoteAcquisitionEvent):
            counts["quote_acquisitions"]+=1
            counts["quote_observations"]+=len(event.observations)
            counts["selected_quote_observations"]+=sum(r.symbol==symbol for r in event.observations)
            source,kind=event.acquisition,"quote"
        else:
            raise ValueError("Unexpected source event")
        values=(engine.evaluate(symbol,at=instant),) if symbol in affected else ()
        quote_values=tuple(select(v,INITIAL_TARGETS) for v in values)
        for v in quote_values:
            for t in INITIAL_TARGETS:
                quote_expected[t].append((event.event_id,instant,v.results[t],str(v.tier)))
        quote_writer.append(event,quote_values)
        candle_writer.append(event_id="journal:"+event.event_id,kind=kind,at=instant,
                   source_hash=source.content_sha256,
                   snapshots=tuple(select(v,VOLUME_TARGETS) for v in values))
    while boundary<=engine.closing:
        publish_boundary(boundary)
        boundary+=OHLCV_INTERVAL
    return dict(counts),expected,quote_expected


def verify_outputs(quote_path,candle_path,expected,quote_expected,symbol):
    checks=check_readback(candle_path,expected,(symbol,))
    reader=IndicatorSeriesReader(quote_path)
    quote_checks={}
    for target,desired in quote_expected.items():
        actual=list(reader.iter_series(symbol,target))
        got=[(p.event_id,p.evaluated_at_utc,p.result,p.tier) for p in actual]
        quote_checks[target]={"points":len(actual),"numeric":sum(p.result.value is not None for p in actual),
                              "matches":got==desired}
    volume_checks=checks["numeric_boundary_comparisons_by_target"]
    good=(checks["readback_mismatches"]==0 and all(n>0 for n in volume_checks.values())
          and all(c["matches"] and c["numeric"]>0 for c in quote_checks.values()))
    return good,{"quote_checks":quote_checks,"numeric_candle_boundaries":volume_checks,
                 "candle_readback_mismatches":checks["readback_mismatches"],
                 "candle_close":{t:d["close_as_of"] for t,d in checks["readback"][symbol].items()}}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file",type=Path,required=True)
    parser.add_argument("--rest-evidence",type=Path,required=True)
    parser.add_argument("--history-evidence",type=Path,required=True)
    parser.add_argument("--symbol",default="MSFT")
    args=parser.parse_args(argv)
    stage="finished_session"
    try:
        plan=args.plan_file.resolve()
        day,journal,bounds,_=read_finished_plan(plan)
        session=SessionSpec(day,*bounds)
        stage="retained_evidence"
        snapshot=load_session(args.rest_evidence,args.symbol,session)
        baseline=load_reference(args.history_evidence,args.symbol,session)
        identity=source_identity(plan,journal)
        source={**identity,"massive_inputs":input_identity(snapshot,baseline)}
        implementation={**candle_implementation_identity(),
             "persist_mixed_indicator_series.py":sha256_file(Path(__file__)),
             "massive_minute_adapter.py":sha256_file(ROOT/"src"/"mb_market_data"/"massive_minute_adapter.py"),
             "normalized_history.py":sha256_file(ROOT/"src"/"mb_market_data"/"normalized_history.py"),
             "probe_massive_rest_pilot.py":sha256_file(ROOT/"probes"/"probe_massive_rest_pilot.py"),
             "probe_massive_history_pilot.py":sha256_file(ROOT/"probes"/"probe_massive_history_pilot.py")}
        stage="replay"
        reader=QuoteJournalReplayReader(journal)
        _check(reader.schema_version==HIERARCHY_SCHEMA_VERSION and reader.session_date==day,"Wrong journal identity")
        reader.store=ReadOnlyStore(journal,session_date=day,schema_version=reader.schema_version)
        engine=IncrementalQuoteEngine(session_date=day,session_open=bounds[0],session_close=bounds[1],
              active_targets=SUPPORTED_TARGETS,rolling_seconds=60,candle_basis=MASSIVE_CANDLE_BASIS,
              poll_seconds_by_run=reader.poll_seconds_by_run())
        qconfig=configuration(session_date=day,session_open=bounds[0],session_close=bounds[1],
                     rolling_seconds=60,symbols=(args.symbol,),source_identity=source,
                     implementation_identity=implementation)
        cconfig=candle_configuration(session_date=day,session_open=bounds[0],session_close=bounds[1],
                     symbols=(args.symbol,),source_identity={**source,"schedule":SCHEDULE},
                     implementation_identity=implementation)
        folder=ROOT/"output"/"mixed-indicator-series-qa"/f"{day}-{args.symbol}-{uuid4().hex[:8]}"
        folder.mkdir(parents=True,exist_ok=False)
        qpath,cpath=folder/"quote.sqlite3",folder/"candle.sqlite3"
        print("Replaying finished quote journal with pinned Massive evidence...",file=sys.stderr,flush=True)
        with IndicatorSeriesWriter(qpath,config=qconfig) as qw,CandleSeriesWriter(cpath,config=cconfig) as cw:
            counts,expected,quote_expected=replay(reader.events(),engine=engine,quote_writer=qw,
                           candle_writer=cw,snapshot=snapshot,baseline=baseline)
            read_finished_plan(plan)
            _check(source_identity(plan,journal)==identity,"Journal or plan changed during replay")
            qs,cs=qw.finish(),cw.finish()
        stage="readback"
        passed,checks=verify_outputs(qpath,cpath,expected,quote_expected,args.symbol)
        catalog=StoredIndicatorCatalog((qpath,cpath),journal=journal,session_date=day,bounds=bounds)
        passed=bool(passed and counts.get("selected_quote_observations",0)>0
                    and set(catalog.targets)==set(SUPPORTED_TARGETS)
                    and counts["boundary_events"]==(bounds[1]-bounds[0])//OHLCV_INTERVAL
                    and qs["events"]==counts["source_events"]
                    and cs["events"]==counts["source_events"]+counts["boundary_events"])
        report={"result":"PASS" if passed else "INCOMPLETE","session_date":str(day),
                "symbol":args.symbol,"quote_database":str(qpath),"candle_database":str(cpath),
                "candle_source_id":snapshot.source_id,"reference_fingerprint":baseline.source_fingerprint,
                "quote_generation_sha256":qs["generation_sha256"],"candle_generation_sha256":cs["generation_sha256"],
                "source_events":counts,"quote_points":qs["points"],"candle_points":cs["points"],
                "historical_catalog_attached":True,"provider_calls":False,"production_changes":False,
                "original_live_availability":False,**checks}
        (folder/"result.json").write_bytes(_json(report))
        print(json.dumps(report,indent=2))
        return 0 if passed else 1
    except Exception as error:
        print(json.dumps({"result":"BLOCKED","stage":stage,"error_type":type(error).__name__,
                          "detail":str(error)},indent=2))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
