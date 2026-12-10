"""Synthetic historical service, selection handoff and refresh qualification."""
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from run_historical_overlay_service import HistoricalAcquisitionService
from dashboard_quote_observation_journal import parse_args
from mb_market_data.overlay_historical_service import HistoricalServiceChannel, HistoricalSelectionBridge
from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader
from mb_market_data.observation_overlay import ObservationOverlayProjector
from mb_market_data.quote_dashboard import create_quote_dashboard
from mb_market_data.quote_dashboard_replay import QuoteDashboardReplayController
from mb_market_data.quote_journal_replay import MembershipRevisionEvent, ReplayTimeline
from mb_market_data.sampling_membership import SamplingHierarchyRevision
import test_overlay_historical_evidence as fixture

DAY=fixture.DAY
et=fixture.et
candle=fixture.candle


class HistoricalServiceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.data=root/"data"
        self.evidence=root/"evidence"
        self.evidence.mkdir()
        self.at=et(17,0)
        self.monotonic=0
        self.channel=HistoricalServiceChannel(self.evidence,self.data,DAY,clock=lambda:self.at)
        self.reader=HistoricalEvidenceReader(self.evidence,session_date=DAY,
            opens=et(9,30),closes=et(16,0),market_data_root=self.data)
        self.client=Mock()
        self.factory=Mock(return_value=self.client)
        def response(symbol,**kwargs):
            raw=json.dumps({"symbol":symbol,"candles":[candle(et(9,30),10,11,9,10,100)]}).encode()
            return Mock(ok=True,status_code=200,content=raw)
        self.client.price_history.side_effect=response
        self.service=self.make_service()
        self.addCleanup(self.service.close)

    def make_service(self,budget=5):
        service=HistoricalAcquisitionService(self.reader,self.channel,
            {"TEST","OTHER","THIRD"},budget,self.factory,monotonic=lambda:self.monotonic)
        service.status("READY")
        return service

    def select(self,symbol,service=None):
        self.assertTrue(self.channel.publish_selection(symbol,(service or self.service).run_id))

    def advance(self,seconds):
        self.at+=timedelta(seconds=seconds)
        self.monotonic+=seconds

    def controller(self):
        event=MembershipRevisionEvent(SamplingHierarchyRevision(
            DAY,0,et(9,30),("TEST","OTHER","THIRD"),(),(),"synthetic"))
        def make(symbol):
            evidence=self.reader.for_symbol(symbol)
            return ObservationOverlayProjector(cache=evidence.cache,symbol=symbol,session_date=DAY,
                halt_intervals=evidence.daily_intervals,historical_halt_intervals=evidence.completed_intervals,
                historical_halt_anchors=evidence.anchors,historical_close_et=et(16,0),
                historical_evidence_note=evidence.note)
        controller=QuoteDashboardReplayController(
            timeline=ReplayTimeline(DAY,1,event.available_at_utc,event.available_at_utc),
            event_factory=lambda:iter((event,)),overlay_projector_factory=lambda:make("TEST"),
            symbol_projector_factory=make,overlay_end_at_utc=et(16,0))
        controller.finish()
        return controller

    def test_reuse_without_auth_and_latest_selection_coalescing(self):
        fixture.minute_bundle(self.evidence,"TEST",[candle(et(9,30),8,8,8,8,1)])
        self.select("OTHER")
        self.select("TEST")
        self.assertTrue(self.service.tick())
        self.factory.assert_not_called()
        self.assertEqual(self.service.results["TEST"]["status"],"REUSE_EXISTING")
        self.assertNotIn("OTHER",self.service.results)

    def test_single_client_budget_spacing_and_no_duplicate(self):
        service=self.make_service(2)
        self.addCleanup(service.close)
        self.select("TEST",service)
        self.assertTrue(service.tick())
        self.assertEqual(service.used,1)
        self.select("TEST",service)
        self.assertTrue(service.tick())
        self.select("OTHER",service)
        self.assertTrue(service.tick())
        self.assertEqual(self.channel.status()["state"],"WAITING_PACE")
        self.advance(12)
        self.select("OTHER",service)
        self.assertFalse(service.tick())
        self.assertEqual(service.used,2)
        self.assertEqual(self.channel.status()["state"],"BUDGET_EXHAUSTED")
        self.factory.assert_called_once()
        self.assertEqual(self.client.price_history.call_count,2)
        self.client.close.assert_not_called()
        self.assertFalse(service.tick())
        service.close()
        self.client.close.assert_called_once()

    def test_old_run_and_expired_selection_ignored(self):
        self.select("TEST")
        other=self.make_service()
        self.assertIsNone(self.channel.selected(other.run_id))
        self.select("OTHER",other)
        self.advance(13)
        self.assertIsNone(self.channel.selected(other.run_id))
        other.tick()
        self.factory.assert_not_called()

    def test_changed_selection_during_auth_does_not_request_old_symbol(self):
        self.select("TEST")
        def factory():
            self.select("OTHER")
            return self.client
        self.service.client_factory=factory
        self.assertTrue(self.service.tick())
        self.client.price_history.assert_not_called()
        self.assertTrue(self.service.tick())
        self.assertEqual(self.client.price_history.call_args.args,("OTHER",))

    def test_unlisted_symbol_never_authenticates(self):
        self.select("UNKNOWN")
        self.service.tick()
        self.assertEqual(self.service.results["UNKNOWN"]["status"],"NOT_LISTED_IN_JOURNAL")
        self.factory.assert_not_called()

    def test_http_failure_stops_without_retry(self):
        self.client.price_history.side_effect=None
        self.client.price_history.return_value=Mock(ok=False,status_code=429)
        self.select("TEST")
        self.assertFalse(self.service.tick())
        self.assertEqual(self.service.used,1)
        self.assertEqual(self.channel.status()["state"],"FAILED")
        self.assertFalse(self.service.tick())
        self.client.price_history.assert_called_once()
        self.assertFalse((self.evidence/f"{DAY}-TEST"/"minute").exists())

    def test_bridge_refresh_preserves_selected_symbol_and_replay_clock(self):
        controller=self.controller()
        before=controller.snapshot()
        bridge=HistoricalSelectionBridge(self.channel)
        self.assertFalse(bridge.tick(controller)[0])
        self.assertEqual(self.channel.selected(self.service.run_id),"TEST")
        self.service.tick()
        changed,detail=bridge.tick(controller)
        self.assertTrue(changed)
        self.assertIn("SAVED",detail)
        after=controller.snapshot()
        self.assertEqual(after.replay_time_utc,before.replay_time_utc)
        self.assertEqual(after.applied_event_count,before.applied_event_count)
        self.assertEqual(after.observation_overlay.candles[0].volume,100)
        self.assertEqual(after.observation_overlay.quote_points,before.observation_overlay.quote_points)
        self.assertFalse(bridge.tick(controller)[0])
        controller.select_overlay_symbol("OTHER")
        self.assertFalse(controller.refresh_historical_overlay("TEST"))
        self.assertEqual(controller.snapshot().observation_overlay.symbol,"OTHER")

    def test_default_viewer_has_no_historical_acquisition_and_live_is_rejected(self):
        controller=self.controller()
        app=create_quote_dashboard(controller)
        response=app.server.test_client().get("/_dash-layout")
        self.assertNotIn(b"historical-refresh-tick",response.data)
        with self.assertRaisesRegex(ValueError,"separate from Real Time"):
            create_quote_dashboard(controller,live_mode=True,live_refresh=lambda:(0,"ok"),
                                   historical_refresh=lambda:(False,"ok"))

    def test_opt_in_dash_tick_redraws_only_when_evidence_changes(self):
        controller=self.controller()
        bridge=HistoricalSelectionBridge(self.channel)
        app=create_quote_dashboard(controller,historical_refresh=lambda:bridge.tick(controller))
        client=app.server.test_client()
        layout=client.get("/_dash-layout")
        self.assertIn(b"historical-acquisition-status",layout.data)
        key,cb=next((k,v) for k,v in app.callback_map.items()
                    if any(i["id"]=="historical-refresh-tick" for i in v["inputs"]))
        outputs=[{"id":o.component_id,"property":o.component_property} for o in cb["output"]]
        def tick(n):
            response=client.post("/_dash-update-component",json={
                "output":key,"outputs":outputs,"inputs":[
                    {"id":"historical-refresh-tick","property":"n_intervals","value":n}],
                "state":[],"changedPropIds":["historical-refresh-tick.n_intervals"]})
            self.assertEqual(response.status_code,200)
            return response.get_json()["response"]
        self.assertNotIn("historical-refresh-count",tick(0))
        self.service.tick()
        self.assertEqual(tick(1)["historical-refresh-count"]["data"],1)
        self.assertNotIn("historical-refresh-count",tick(2))
        chart=next(v for v in app.callback_map.values()
                   if isinstance(v["output"],list) and any(o.component_id=="observation-overlay-chart"
                       and o.component_property=="figure" for o in v["output"]))
        self.assertTrue(any(i["id"]=="historical-refresh-count" for i in chart["inputs"]))

    def test_cli_requires_explicit_loopback_historical_attachment(self):
        args=["day.sqlite3","--overlay-symbol","TEST","--historical-evidence-root","evidence",
              "--enable-historical-acquisition"]
        self.assertTrue(parse_args(args).enable_historical_acquisition)
        with self.assertRaises(SystemExit):
            parse_args(args+["--host","0.0.0.0"])
        with self.assertRaises(SystemExit):
            parse_args(["day.sqlite3","--overlay-symbol","TEST","--enable-historical-acquisition"])
