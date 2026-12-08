"""Completed generation attachment, historical windows, and optional Dash wiring."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import closing
import sqlite3

import test_incremental_quote_engine as fixtures
import test_indicator_dashboard as dashboard
from test_volume_indicators import DAY,at
from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, VOLUME_TARGETS, INITIAL_TARGETS, RAW_TARGET,
    NORMALIZED_TARGET, REGULAR_VOLUME_TARGET, OVERNIGHT_TURNOVER_TARGET,
)
from mb_market_data.indicator_candle_series import CandleSeriesWriter,candle_configuration
from mb_market_data.indicator_series_store import IndicatorSeriesWriter,configuration
from mb_market_data.overlay_stored_indicators import StoredIndicatorCatalog,matched_source_identity
from mb_market_data.quote_dashboard import create_quote_dashboard
from persist_candle_indicator_series import persist_candle_events,input_manifest,SCHEDULE
from persist_indicator_series import persist_events
from dashboard_quote_observation_journal import parse_args


class TestOverlayStoredIndicators(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.journal = self.root/"output"/"quote_journal"/f"{DAY}.sqlite3"
        self.journal.parent.mkdir(parents=True)
        self.journal.write_bytes(b"synthetic source identity")
        self.plan = self.root/"output"/"daily_session"/str(DAY)/"plan.json"
        self.plan.parent.mkdir(parents=True)
        self.bounds = fixtures.BOUNDS
        self.plan.write_text(json.dumps({
            "contract":"one-unlock-daily-flow-v1","session_date":str(DAY),
            "journal":str(self.journal.resolve()),"data_root":str(self.root.resolve()),
            "opens_at":self.bounds[0].isoformat(),"closes_at":self.bounds[1].isoformat(),
        }),encoding="utf-8")
        self.identity = matched_source_identity(self.journal,DAY,self.bounds)
        f = fixtures.TestIncrementalQuoteEngine()
        f.setUp()
        self.events,self.pinned,_ = f.candle_replay_fixture()

    def candle(self,name="candle.sqlite3",*,complete=True):
        path = self.root/name
        config = candle_configuration(session_date=DAY,session_open=self.bounds[0],
            session_close=self.bounds[1],symbols=("AAA",),
            source_identity={**self.identity,"inputs":input_manifest(self.pinned),"schedule":SCHEDULE},
            implementation_identity={"fixture":"v1"})
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=self.bounds[0],
            session_close=self.bounds[1],active_targets=VOLUME_TARGETS)
        with CandleSeriesWriter(path,config=config) as writer:
            persist_candle_events(iter(self.events),engine=engine,writer=writer,pinned=self.pinned)
            if complete:
                writer.finish()
        return path

    def quote(self):
        path = self.root/"quote.sqlite3"
        config = configuration(session_date=DAY,session_open=self.bounds[0],
            session_close=self.bounds[1],rolling_seconds=60,
            source_identity=self.identity,implementation_identity={"fixture":"v1"})
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=self.bounds[0],
            session_close=self.bounds[1])
        with IndicatorSeriesWriter(path,config=config) as writer:
            persist_events(iter(self.events),engine=engine,writer=writer,lookup=lambda s,d:None)
            writer.finish()
        return path

    def catalog(self,*paths,**kwargs):
        return StoredIndicatorCatalog(paths,journal=self.journal,session_date=DAY,
                                       bounds=self.bounds,**kwargs)

    def test_combined_readers_and_rolling_window_identity(self):
        catalog = self.catalog(self.candle(),self.quote())
        self.assertEqual(set(catalog.targets),set(INITIAL_TARGETS+VOLUME_TARGETS))
        stored = catalog.as_of(symbol="AAA",session_date=DAY,target=OVERNIGHT_TURNOVER_TARGET,
                               at=at(9,40))
        self.assertEqual(stored.latest.result.value,10)
        self.assertEqual(stored.source_kind,"candle")
        quote = catalog.as_of(symbol="AAA",session_date=DAY,target=RAW_TARGET,at=at(9,40))
        self.assertIsNotNone(quote.latest)
        self.assertEqual(quote.source_kind,"quote")
        wrong = catalog.as_of(symbol="AAA",session_date=DAY,target=NORMALIZED_TARGET,
                              at=at(9,40),rolling_seconds=30)
        self.assertIsNone(wrong.latest)
        self.assertIn("60 s",wrong.reason)
        self.assertEqual(len(catalog.descriptions),2)

    def test_predecessor_and_inclusive_cutoff_no_future_or_other_date(self):
        catalog = self.catalog(self.candle(),cache_series=1)
        request = dict(symbol="AAA",session_date=DAY,target=OVERNIGHT_TURNOVER_TARGET)
        before = catalog.as_of(**request,at=at(9,34))
        self.assertIsNone(before.latest)
        tied = catalog.window(**request,start=at(9,35),end=at(9,35))
        self.assertGreaterEqual(len(tied.points),2)
        self.assertEqual(tied.latest.result.value,10)
        self.assertIsNone(tied.predecessor)
        later = catalog.window(**request,start=at(9,36),end=at(9,44))
        self.assertEqual(later.points,())
        self.assertEqual(later.predecessor.result.value,10)
        self.assertIsNone(catalog.as_of(symbol="BBB",session_date=DAY,
            target=OVERNIGHT_TURNOVER_TARGET,at=at(9,40)).latest)
        self.assertEqual(catalog.as_of(**request,at=at(9,40)).latest.result.value,10)
        wrong = catalog.as_of(symbol="AAA",session_date=DAY+timedelta(days=1),
            target=OVERNIGHT_TURNOVER_TARGET,at=at(9,40,day=DAY+timedelta(days=1)))
        self.assertIsNone(wrong.latest)
        self.assertIn("trading date",wrong.reason)

    def test_reject_changed_source_incomplete_and_duplicate_kind(self):
        good = self.candle()
        with self.assertRaisesRegex(ValueError,"complete"):
            self.catalog(self.candle("incomplete.sqlite3",complete=False))
        with self.assertRaisesRegex(ValueError,"at most one"):
            self.catalog(good,self.candle("other.sqlite3"))
        self.journal.write_bytes(b"different source")
        with self.assertRaisesRegex(ValueError,"identity differs"):
            self.catalog(good)

    def test_detect_corruption_at_attachment_and_file_change_after_read(self):
        path = self.candle()
        catalog = self.catalog(path)
        request = dict(symbol="AAA",session_date=DAY,target=REGULAR_VOLUME_TARGET,at=at(9,40))
        self.assertIsNotNone(catalog.as_of(**request).latest)
        with closing(sqlite3.connect(path)) as db:
            with db:
                db.execute("UPDATE points SET value=123456 WHERE definition_id=?",
                           (REGULAR_VOLUME_TARGET,))
        with self.assertRaisesRegex(ValueError,"changed"):
            catalog.as_of(**request)
        with self.assertRaises(ValueError):
            self.catalog(path)

    def test_dash_read_only_summary_follows_selected_symbol_and_seek(self):
        catalog = self.catalog(self.candle())
        controller = dashboard.make_controller()
        app = create_quote_dashboard(controller,indicator_session_bounds=dashboard.BOUNDS,
                                     stored_indicator_catalog=catalog)
        client = app.server.test_client()
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code,200)
        layout = response.get_json()
        key = f"stored-indicator-{REGULAR_VOLUME_TARGET}-value"
        self.assertEqual(dashboard.find_component(layout,key)["children"],"300")
        # Real callback at the earlier cursor and after a symbol switch.
        harness = dashboard.TestIndicatorDashboard()
        self.addCleanup(harness.doCleanups)
        controller.seek(at(9,34))
        response = harness.refresh(app,client)
        self.assertEqual(response.status_code,200)
        self.assertEqual(dashboard.find_component(response.get_json(),key)["children"],"—")
        controller.select_overlay_symbol("BBB")
        response = harness.refresh(app,client,symbol="BBB",symbol_trigger=True)
        self.assertEqual(response.status_code,200)
        self.assertEqual(dashboard.find_component(response.get_json(),key)["children"],"—")
        self.assertIn("BBB",dashboard.find_component(response.get_json(),"stored-indicator-context")["children"])

    def test_cli_explicit_historical_only_attachment(self):
        args = parse_args(["journal.sqlite3","--overlay-symbol","AAA",
                           "--stored-indicator-series","candle.sqlite3",
                           "--stored-indicator-series","quote.sqlite3"])
        self.assertEqual(args.stored_indicator_series,[Path("candle.sqlite3"),Path("quote.sqlite3")])
        for extra in (["--real-time-data-root","root"],["--host","0.0.0.0"],
                      ["--historical-evidence-root","root","--enable-historical-acquisition"]):
            with self.subTest(extra=extra),self.assertRaises(SystemExit):
                parse_args(["journal.sqlite3","--overlay-symbol","AAA",
                            "--stored-indicator-series","candle.sqlite3",*extra])


if __name__ == "__main__":
    unittest.main()
