"""Synthetic retained-evidence and selected mixed historical replay."""
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_massive_history_pilot import REQUEST, RECEIPT, KEY, fixture
from test_normalized_history import request_fixture, snapshot_fixture, prepare
import test_incremental_quote_engine as incremental
from test_volume_indicators import DAY, at
from probe_massive_history_pilot import run_history, _ms
from probe_massive_rest_pilot import run_pilot
from persist_mixed_indicator_series import load_reference,load_session,input_identity,replay
from mb_market_data.history_stats import SessionSpec
from mb_market_data.indicator_inputs import CandleInputSnapshot,CandleInputBar
from mb_market_data.massive_minute_adapter import MASSIVE_CANDLE_BASIS
from mb_market_data.incremental_quote_engine import IncrementalQuoteEngine,SUPPORTED_TARGETS,RELATIVE_VOLUME_TARGET
from mb_market_data.indicator_candle_series import CandleSeriesWriter,candle_configuration,CandleSeriesReader
from mb_market_data.indicator_series_store import IndicatorSeriesWriter,configuration,IndicatorSeriesReader
from mb_market_data.overlay_stored_indicators import StoredIndicatorCatalog,matched_source_identity


class TestMixedIndicatorSeries(unittest.TestCase):
    def test_rebuild_reference_from_retained_ranges_and_reject_tampering(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def fake(path,key):
                i=len(calls)
                calls.append(path)
                return 200,fixture(REQUEST,i)
            result=run_history(tmp,REQUEST,KEY,clock=lambda:RECEIPT,transport=fake)
            self.assertEqual(result["result"],"PASS")
            folder=Path(result["evidence_folder"])
            baseline=load_reference(folder,REQUEST.symbol,REQUEST.target)
            self.assertEqual(baseline.source_fingerprint,result["source_fingerprint"])
            self.assertEqual(baseline.points[-1].median_volume,3.0000155)
            path=folder/"range-1-raw.json"
            path.write_bytes(path.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                load_reference(folder,REQUEST.symbol,REQUEST.target)

    def test_rebuild_single_session_and_reject_changed_manifest(self):
        with TemporaryDirectory() as tmp:
            session=REQUEST.prior_sessions[-1]
            pre=session.opens_at-timedelta(minutes=5)
            raw=('{"ticker":"AAA","status":"OK","adjusted":false,"resultsCount":2,'
                 '"results":[{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":1.000001},'
                 '{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":2.000002}]}'%(_ms(pre),_ms(session.opens_at))).encode()
            result=run_pilot(tmp,"AAA",session,KEY,clock=lambda:RECEIPT,transport=lambda p,k:(200,raw))
            self.assertEqual(result["result"],"PASS")
            folder=Path(result["evidence_folder"])
            snapshot=load_session(folder,"AAA",session)
            self.assertEqual(snapshot.source_id,result["source_id"])
            self.assertEqual([b.volume_micros for b in snapshot.candles],[1000001,2000002])
            manifest=folder/"five-minute-manifest.json"
            manifest.write_bytes(manifest.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"manifest mismatch"):
                load_session(folder,"AAA",session)

    def test_selected_mixed_replay_and_catalog_identity(self):
        f=incremental.TestIncrementalQuoteEngine()
        f.setUp()
        events,_,_=f.candle_replay_fixture()
        request=request_fixture(target=DAY,short_target=True)
        baseline=prepare(request,snapshot_fixture(request))
        snapshot=CandleInputSnapshot(MASSIVE_CANDLE_BASIS,"AAA",DAY,at(0,0),at(13,0),
            at(13,1),"a"*64,(CandleInputBar("AAA",at(9,25),10,11,9,10,100000001),
                            CandleInputBar("AAA",at(9,30),10,11,9,10,1000001)))
        engine=IncrementalQuoteEngine(session_date=DAY,session_open=incremental.OPEN,
             session_close=incremental.CLOSE,candle_basis=MASSIVE_CANDLE_BASIS,active_targets=SUPPORTED_TARGETS)
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            journal=root/"output"/"journal"/f"{DAY}.sqlite3"
            journal.parent.mkdir(parents=True)
            journal.write_bytes(b"synthetic journal identity")
            plan=root/"output"/"daily_session"/str(DAY)/"plan.json"
            plan.parent.mkdir(parents=True)
            plan.write_text(json.dumps({"contract":"one-unlock-daily-flow-v1","session_date":str(DAY),
                        "journal":str(journal.resolve()),"data_root":str(root.resolve()),
                        "opens_at":incremental.OPEN.isoformat(),"closes_at":incremental.CLOSE.isoformat()}))
            source={**matched_source_identity(journal,DAY,incremental.BOUNDS),
                    "massive_inputs":input_identity(snapshot,baseline)}
            common=dict(session_date=DAY,session_open=incremental.OPEN,session_close=incremental.CLOSE,
                        symbols=("AAA",),source_identity=source,implementation_identity={"fixture":"v1"})
            qp,cp=root/"quote.sqlite3",root/"candle.sqlite3"
            with IndicatorSeriesWriter(qp,config=configuration(**common,rolling_seconds=60)) as qw, \
                    CandleSeriesWriter(cp,config=candle_configuration(**common)) as cw:
                counts,expected,quote_expected=replay(events,engine=engine,quote_writer=qw,candle_writer=cw,
                                                     snapshot=snapshot,baseline=baseline)
                qs,cs=qw.finish(),cw.finish()
            self.assertEqual(qs["symbols"],1)
            self.assertEqual(qs["events"],len(events))
            self.assertEqual(cs["events"],len(events)+42)
            self.assertEqual(counts["selected_quote_observations"],2)
            self.assertEqual(len(expected),42)
            qr=IndicatorSeriesReader(qp)
            for t,wanted in quote_expected.items():
                actual=list(qr.iter_series("AAA",t))
                self.assertEqual([(p.event_id,p.evaluated_at_utc,p.result,p.tier) for p in actual],wanted)
                self.assertEqual(list(qr.iter_series("BBB",t)),[])
            point=CandleSeriesReader(cp).as_of("AAA",RELATIVE_VOLUME_TARGET,at(9,35))
            self.assertEqual(point.result.status,"ready")
            self.assertEqual(point.provenance["candle_source_id"],snapshot.source_id)
            catalog=StoredIndicatorCatalog((qp,cp),journal=journal,session_date=DAY,bounds=incremental.BOUNDS)
            self.assertEqual(set(catalog.targets),set(SUPPORTED_TARGETS))
            self.assertTrue(all("Massive OHLCV" in d for d in catalog.descriptions))
            self.assertEqual(catalog.require_massive_chart_input(snapshot),input_identity(snapshot,baseline))
            self.assertIsNone(catalog.massive_inputs_for("BBB",DAY))
            from dataclasses import replace
            with self.assertRaisesRegex(ValueError,"identity differs"):
                catalog.require_massive_chart_input(replace(snapshot,source_payload_sha256="b"*64))
            from mb_market_data.indicator_inputs import HistoricalNormalizedCandleView
            from mb_market_data.observation_overlay import ObservationOverlayProjector
            from mb_market_data.observation_overlay_view import build_observation_overlay_figure
            from mb_market_data.overlay_stored_indicator_view import build_stored_indicator_figure
            from mb_market_data.overlay_indicators import build_volume_indicator_snapshot
            from mb_market_data.indicator_view import mixed_indicator_children
            from mb_market_data.incremental_quote_engine import REGULAR_VOLUME_TARGET
            from dash import html
            projector=ObservationOverlayProjector(cache=HistoricalNormalizedCandleView(snapshot),
                  symbol="AAA",session_date=DAY)
            for event in events:
                projector.apply(event)
            def component(value,identity):
                if isinstance(value,(list,tuple)):
                    for child in value:
                        found=component(child,identity)
                        if found is not None:
                            return found
                    return None
                if getattr(value,"id",None)==identity:
                    return value
                return component(getattr(value,"children",()),identity) if hasattr(value,"children") else None
            for cutoff in (at(9,34),at(9,35),at(9,40),at(13,0)):
                overlay=projector.snapshot(cutoff)
                quote=build_volume_indicator_snapshot(replace(overlay,cache=None,candles=()),
                                      session_open=incremental.OPEN,session_close=incremental.CLOSE)
                children=mixed_indicator_children(html,overlay,quote,catalog,rolling_seconds=60)
                cell=component(children,"indicator-summary-3-value")
                expected_point=catalog.as_of(symbol="AAA",session_date=DAY,
                              target=REGULAR_VOLUME_TARGET,at=cutoff).latest
                if expected_point is None or expected_point.result.value is None:
                    self.assertEqual(cell.children,"—")
                else:
                    self.assertEqual(cell.children,"1.000001 shares")
                    plot=build_stored_indicator_figure(catalog,overlay,REGULAR_VOLUME_TARGET)
                    self.assertEqual(plot.data[0].y[-1],expected_point.result.value)
                if cutoff>=at(9,35):
                    chart=build_observation_overlay_figure(overlay,off_hours=False,detailed_hover=True,shift_hover=True)
                    bars=next(t for t in chart.data if t.name=="Volume")
                    self.assertEqual(tuple(bars.y),(1.000001,))
                    self.assertIn("Massive unadjusted REST",bars.hovertemplate)
                else:
                    self.assertFalse(any(b.start_et>=at(9,30) for b in overlay.candles))
            overlay=projector.snapshot(at(9,40))
            quote=build_volume_indicator_snapshot(replace(overlay,cache=None,candles=()),
                             session_open=incremental.OPEN,session_close=incremental.CLOSE)
            changed=mixed_indicator_children(html,overlay,quote,catalog,rolling_seconds=30)
            self.assertEqual(component(changed,"indicator-summary-1-value").children,"—")
            self.assertIn("60 s",component(changed,"indicator-summary-1-status").title)

    def test_selected_writer_rejects_missing_selected_membership(self):
        f=incremental.TestIncrementalQuoteEngine()
        f.setUp()
        with TemporaryDirectory() as tmp:
            config=configuration(session_date=DAY,session_open=incremental.OPEN,
               session_close=incremental.CLOSE,rolling_seconds=60,symbols=("AAA",),
               source_identity={"fixture":1},implementation_identity={"fixture":1})
            with IndicatorSeriesWriter(Path(tmp)/"q.sqlite3",config=config) as writer:
                with self.assertRaises(ValueError):
                    writer.append(f.membership(),())



    def test_normalized_chart_visibility_exact_fraction_and_historical_only_cli(self):
        from mb_market_data.indicator_inputs import HistoricalNormalizedCandleView
        from dashboard_quote_observation_journal import parse_args
        from mb_market_data.observation_overlay import ObservationOverlayProjector
        snapshot=CandleInputSnapshot(MASSIVE_CANDLE_BASIS,"AAA",DAY,at(0,0),at(13,0),
                  at(13,1),"a"*64,(CandleInputBar("AAA",at(12,55),10,11,9,10,1234567),))
        view=HistoricalNormalizedCandleView(snapshot)
        self.assertEqual(view.visible_candles(at(12,59,59)),())
        self.assertEqual(view.visible_candles(at(13,0))[0].volume,1.234567)
        self.assertEqual(view.candles[0].volume_micros,1234567)
        projector=ObservationOverlayProjector(cache=view,symbol="AAA",session_date=DAY)
        self.assertEqual(len(projector.snapshot(at(13,0)).candles),1)
        with self.assertRaises(TypeError):
            projector.update_live_cache(view)
        args=["journal.sqlite3","--overlay-symbol","AAA","--massive-rest-evidence","rest",
              "--stored-indicator-series","quote.sqlite3","--stored-indicator-series","candle.sqlite3"]
        self.assertEqual(parse_args(args).massive_rest_evidence,Path("rest"))
        for extra in (["--real-time-data-root","root"],["--observation-overlay-cache","old.json"],
                      ["--historical-evidence-root","other"],["--host","0.0.0.0"]):
            with self.assertRaises(SystemExit):
                parse_args(args+extra)
