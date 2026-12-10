"""Completed generation attachment, historical windows, and optional Dash wiring."""
from dataclasses import replace
from unittest.mock import Mock
from mb_market_data.overlay_stored_indicator_view import build_stored_indicator_figure
from mb_market_data.overlay_stored_indicators import StoredSeriesWindow
from mb_market_data.indicator_series_store import StoredIndicatorPoint
from mb_market_data.indicator_core import IndicatorResult, INDICATOR_DEFINITIONS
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

    def test_stored_candle_plot_exact_prefix_and_held_endpoint(self):
        catalog = self.catalog(self.candle())
        overlay = dashboard.make_controller().snapshot().observation_overlay
        overlay = replace(overlay,replay_time_utc=at(9,44))
        fig = build_stored_indicator_figure(catalog,overlay,OVERNIGHT_TURNOVER_TARGET)
        trace = fig.data[0]
        self.assertEqual(trace.line.shape,"hv")
        self.assertFalse(trace.connectgaps)
        self.assertEqual(trace.y[-1],10)
        self.assertEqual(trace.x[-1],"2026-11-27T09:44:00")
        self.assertEqual(trace.customdata[-1][0],"Held value (display only)")
        self.assertTrue(all(x<="2026-11-27T09:44:00" for x in trace.x))
        self.assertEqual(trace.marker.size[-1],0)
        self.assertIn("09:35:00 ET",trace.customdata[-1][1])
        self.assertTrue(any(y is None for y in trace.y))
        self.assertEqual(fig.layout.yaxis.ticksuffix,"%")

    def test_stored_plot_missing_date_symbol_and_rolling_window(self):
        catalog = self.catalog(self.candle(),self.quote())
        overlay = dashboard.make_controller().snapshot().observation_overlay
        cases = (
            (replace(overlay,session_date=DAY+timedelta(days=1)),REGULAR_VOLUME_TARGET,60,"trading date"),
            (replace(overlay,symbol="BBB"),REGULAR_VOLUME_TARGET,60,"No stored series"),
            (replace(overlay,replay_time_utc=at(9,34)),REGULAR_VOLUME_TARGET,60,"No stored publication"),
            (overlay,NORMALIZED_TARGET,30,"selected window is 30 s"),
        )
        for source,target,seconds,reason in cases:
            with self.subTest(target=target,reason=reason):
                figure = build_stored_indicator_figure(catalog,source,target,rolling_seconds=seconds)
                self.assertFalse(figure.data)
                self.assertTrue(any(reason in a.text for a in figure.layout.annotations))

    def test_quote_plot_percent_conversion_and_no_synthetic_endpoint(self):
        overlay = dashboard.make_controller().snapshot().observation_overlay
        definition = INDICATOR_DEFINITIONS[NORMALIZED_TARGET]
        result = IndicatorResult(definition.definition_id,definition.version,.02,
            definition.unit,"ready","fixture",at(9,36),definition.dependencies)
        point = StoredIndicatorPoint("AAA",1,"q",at(9,36),"hot",result)
        catalog = Mock(day=DAY,bounds=self.bounds,targets=(NORMALIZED_TARGET,))
        catalog.window.return_value = StoredSeriesWindow(
            NORMALIZED_TARGET,"quote","fixture",(point,),None)
        figure = build_stored_indicator_figure(catalog,overlay,NORMALIZED_TARGET,theme="light")
        self.assertEqual(tuple(figure.data[0].y),(2.0,))
        self.assertEqual(figure.data[0].mode,"markers")
        self.assertEqual(tuple(figure.data[0].x),("2026-11-27T09:36:00",))
        self.assertEqual(figure.layout.yaxis.ticksuffix,"%")
        self.assertEqual(figure.layout.template.layout.paper_bgcolor,"white")

    def test_stored_plot_callback_selection_seek_and_default_viewer(self):
        catalog = self.catalog(self.candle())
        controller = dashboard.make_controller()
        app = create_quote_dashboard(controller,indicator_session_bounds=dashboard.BOUNDS,
                                     stored_indicator_catalog=catalog)
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        tree = layout.get_json()
        selected = dashboard.find_component(tree,"stored-indicator-plot-target")
        self.assertEqual(selected["data"],REGULAR_VOLUME_TARGET)
        self.assertNotIn("options",selected)
        callback = app.callback_map["stored-indicator-plot.figure"]
        values = {"replay-clock":"fixture","membership-selected-symbol":"AAA",
                  "indicator-rolling-seconds":60,
                  "stored-indicator-plot-target":OVERNIGHT_TURNOVER_TARGET,
                  "theme-preference":"dark"}

        def refresh(trigger):
            response = client.post("/_dash-update-component",json={
                "output":"stored-indicator-plot.figure",
                "outputs":{"id":"stored-indicator-plot","property":"figure"},
                "changedPropIds":[trigger],
                "inputs":[dict(item,value=values[item["id"]]) for item in callback["inputs"]],
                "state":[],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code,200)
            return response.get_json()["response"]["stored-indicator-plot"]["figure"]

        figure = refresh("stored-indicator-plot-target.data")
        self.assertEqual(figure["data"][0]["y"][-1],10)
        controller.seek(at(9,34))
        figure = refresh("replay-clock.children")
        self.assertEqual(figure["data"],[])
        controller.select_overlay_symbol("BBB")
        values["membership-selected-symbol"]="BBB"
        figure = refresh("membership-selected-symbol.data")
        self.assertEqual(figure["data"],[])
        self.assertIn("No stored series",figure["layout"]["annotations"][0]["text"])
        default = create_quote_dashboard(dashboard.make_controller(),
                                         indicator_session_bounds=dashboard.BOUNDS)
        self.assertIn("stored-indicator-plot.figure",default.callback_map)
        response = default.server.test_client().get("/_dash-layout")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code,200)
        tree = response.get_json()
        figure = dashboard.find_component(tree,"stored-indicator-plot")["figure"]
        self.assertEqual(figure["data"],[])
        self.assertEqual(figure["layout"]["annotations"][0]["text"],"No indicator series attached.")
        self.assertIsNone(dashboard.find_component(tree,"stored-indicator-summary"))

    def test_indicator_workspace_places_plot_beside_summary(self):
        catalog = self.catalog(self.candle())
        app = create_quote_dashboard(dashboard.make_controller(),
                                     indicator_session_bounds=dashboard.BOUNDS,
                                     stored_indicator_catalog=catalog)
        client = app.server.test_client()
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        tree = response.get_json()
        workspace = dashboard.find_component(tree,"indicator-workspace")
        self.assertIn("indicator-workspace-with-plot",workspace["className"])
        children = workspace["children"]
        self.assertEqual(len(children),2)
        self.assertEqual(children[0]["props"]["id"],"indicator-workspace-summary")
        self.assertIsNotNone(dashboard.find_component(children[0],"indicator-summary-table"))
        self.assertEqual(children[1]["props"]["id"],"stored-indicator-plot-panel")
        self.assertFalse(dashboard.find_component(children[0],"stored-indicator-summary")["open"])
        self.assertIsNotNone(dashboard.find_component(children[1],"stored-indicator-plot"))
        stylesheet = client.get("/assets/indicators.css")
        self.addCleanup(stylesheet.close)
        self.assertEqual(stylesheet.status_code,200)
        self.assertIn(b".indicator-workspace-with-plot",stylesheet.data)
        self.assertIn(b"flex-wrap: wrap",stylesheet.data)

    def test_stored_plot_uses_same_svg_hover_fill_override_as_charts(self):
        from pathlib import Path
        import re
        from mb_market_data.quote_dashboard import ASSETS_DIRECTORY
        css = (Path(ASSETS_DIRECTORY)/"quote_dashboard.css").read_text(encoding="utf-8")
        shared = next(
            (body for selectors,body in re.findall(r"([^{}]+)\{([^{}]+)\}",css)
             if all(selector in selectors for selector in (
                 ".overlay-chart .hoverlayer .hovertext path",
                 ".overlay-chart .hoverlayer .hovertext rect",
                 "#stored-indicator-plot .hoverlayer .hovertext path",
                 "#stored-indicator-plot .hoverlayer .hovertext rect"))),
            None,
        )
        self.assertIsNotNone(shared)
        self.assertIn("fill: var(--overlay-hover-bg) !important",shared)
        self.assertIn("fill-opacity: 1 !important",shared)
        self.assertIn("stroke: var(--overlay-hover-border) !important",shared)
        self.assertIn("stroke-width: 1px !important",shared)

    def test_plot_hover_matches_price_chart_in_both_themes(self):
        from mb_market_data.observation_overlay_view import overlay_hoverlabel
        catalog = self.catalog(self.candle())
        overlay = dashboard.make_controller().snapshot().observation_overlay
        for theme in ("dark","light"):
            figure = build_stored_indicator_figure(catalog,overlay,REGULAR_VOLUME_TARGET,theme=theme)
            self.assertEqual(figure.layout.hoverlabel.to_plotly_json(),overlay_hoverlabel(theme))
            self.assertIn("Published:",figure.data[0].hovertemplate)
            self.assertIn("Data through:",figure.data[0].hovertemplate)

    def test_table_selection_keeps_existing_columns_and_auxiliary_rows(self):
        from mb_market_data.overlay_stored_indicator_view import ROW_TARGETS
        catalog = self.catalog(self.candle(),self.quote())
        app = create_quote_dashboard(dashboard.make_controller(),
                                     indicator_session_bounds=dashboard.BOUNDS,
                                     stored_indicator_catalog=catalog)
        client = app.server.test_client()
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        tree = response.get_json()
        for table_id,keys in (("indicator-summary-table",tuple(str(i) for i in range(1,9))),
                              ("indicator-auxiliary-summary-table",("3a","4a","1-raw"))):
            table = dashboard.find_component(tree,table_id)
            body = table["children"][1]["props"]["children"]
            self.assertEqual(len(body),len(keys))
            for row,key in zip(body,keys):
                self.assertEqual(row["props"]["data-indicator-target"],ROW_TARGETS[key])
                cells = row["props"]["children"]
                self.assertEqual(len(cells),5)
                button = cells[1]["props"]["children"]
                self.assertEqual(button["type"],"Button")
                self.assertEqual(button["props"]["type"],"button")
        script = client.get("/assets/indicator_table_selection.js")
        self.addCleanup(script.close)
        self.assertEqual(script.status_code,200)
        self.assertIn(b'set_props("stored-indicator-plot-target"',script.data)
        self.assertIn(b'indicator-row-selected',script.data)
        self.assertEqual(response.data.count(b'"id":"indicator-rolling-seconds"'),1)
        self.assertEqual(dashboard.find_component(tree,"stored-indicator-rolling-settings")["style"],
                         {"display":"none"})

    def test_definition_callback_moves_contextual_settings_and_handles_missing_targets(self):
        from mb_market_data.overlay_stored_indicator_view import AUX_VOLUME
        catalog = self.catalog(self.candle(),self.quote())
        app = create_quote_dashboard(dashboard.make_controller(),
                                     indicator_session_bounds=dashboard.BOUNDS,
                                     stored_indicator_catalog=catalog)
        client = app.server.test_client()
        key,callback = next((k,v) for k,v in app.callback_map.items()
            if isinstance(v["output"],list) and any(
                o.component_id=="stored-indicator-definition" for o in v["output"]))
        def select(target,seconds=60):
            response = client.post("/_dash-update-component",json={
                "output":key,
                "outputs":[{"id":o.component_id,"property":o.component_property} for o in callback["output"]],
                "changedPropIds":["stored-indicator-plot-target.data"],
                "inputs":[dict(i,value=target if i["id"]=="stored-indicator-plot-target" else seconds)
                          for i in callback["inputs"]],
                "state":[],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code,200)
            return response.get_json()["response"]
        rolling = select(NORMALIZED_TARGET,30)
        self.assertEqual(rolling["stored-indicator-rolling-settings"]["style"],{"display":"block"})
        self.assertIn("M₃₀",dashboard.find_component(rolling,"stored-indicator-equation")["children"])
        self.assertIn("stored rolling window",dashboard.find_component(
            rolling,"stored-indicator-definition-note")["children"])
        relative = select(VOLUME_TARGETS[-1])
        self.assertEqual(relative["stored-indicator-rolling-settings"]["style"],{"display":"none"})
        self.assertIn("M₃₀(t)",dashboard.find_component(relative,"stored-indicator-equation")["children"])
        missing = select(AUX_VOLUME)
        self.assertIn("No stored generation",dashboard.find_component(
            missing,"stored-indicator-definition-note")["children"])
        overlay = dashboard.make_controller().snapshot().observation_overlay
        figure = build_stored_indicator_figure(catalog,overlay,AUX_VOLUME)
        self.assertFalse(figure.data)
        self.assertIn("No attached generation",figure.layout.annotations[0].text)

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
