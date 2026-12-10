"""Exercise the indicator panel through real Dash layout and callback responses."""

from __future__ import annotations

import json
from dataclasses import replace
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from mb_market_data.observation_overlay import (
    ObservationOverlayOHLCVCache,
    ObservationOverlayProjector,
    OverlayCandle,
)
from mb_market_data.history_stats import BaselinePoint, PreparedBaseline
from mb_market_data.quote_dashboard import create_quote_dashboard
from mb_market_data.quote_dashboard_replay import QuoteDashboardReplayController
from mb_market_data.quote_journal_replay import (
    MembershipRevisionEvent,
    QuoteAcquisitionEvent,
    ReplayTimeline,
)
from mb_market_data.quote_observation_store import StoredAcquisition, StoredQuoteObservation
from mb_market_data.sampling_membership import SamplingHierarchyRevision


ET = ZoneInfo("America/New_York")
UTC = timezone.utc
DAY = date(2026, 11, 27)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 11, 27, hour, minute, second, tzinfo=ET).astimezone(UTC)


BOUNDS = (at(9, 30), at(13, 0))


def history_baseline(
    symbol: str = "AAA", *, first: float = 50, second: float = 200,
    missing_second: bool = False,
) -> PreparedBaseline:
    """Synthetic provider history; no network, catalog or credentials."""
    points = tuple(
        BaselinePoint(
            through_minute=570 + index * 5,
            median_volume=(None if missing_second and index == 2 else
                           first if index == 1 else second * (index - 1)),
            contributing_sessions=29 if missing_second and index == 2 else 30,
            expected_sessions=30,
            missing_sessions=(date(2026, 11, 25),) if missing_second and index == 2 else (),
            short_sessions=(),
        )
        for index in range(1, 43)
    )
    return PreparedBaseline(
        symbol=symbol, target_session=DAY, lookback_sessions=30,
        provider="Schwab", volume_basis="schwab_price_history_5m_as_returned_v1",
        target_open_utc=BOUNDS[0], target_close_utc=BOUNDS[1],
        calendar_version="synthetic dashboard fixture", definition_version=2,
        prepared_at_utc=at(9, 0), source_fingerprint="c" * 64,
        source_ids=("b" * 64,), request_key="d" * 64,
        status="partial" if missing_second else "ready",
        reason="Synthetic prior-session history fixture.", points=points,
    )


def full_day_history_baseline(symbol="AAA", *, daily_median=10_000):
    """Synthetic normal-length schedule with full daily reference."""
    baseline = history_baseline(symbol)
    points = baseline.points + tuple(
        replace(baseline.points[-1], through_minute=minute, median_volume=daily_median)
        for minute in range(13*60+5, 16*60+1, 5)
    )
    return replace(baseline, target_close_utc=at(16, 0), points=points)


def source_cache(
    symbol: str, *, volumes: tuple[int, ...] = (100, 200),
    starts: tuple[int, ...] = (30, 35), received: datetime | None = None,
) -> ObservationOverlayOHLCVCache:
    return ObservationOverlayOHLCVCache(
        symbol=symbol, session_date=DAY, provider="Schwab",
        source="synthetic indicator dashboard fixture",
        acquired_at_utc=received or at(13, 1),
        request_start_et=at(9, 25).astimezone(ET),
        request_end_et=at(9, max(starts) + 5).astimezone(ET),
        source_payload_sha256="a" * 64,
        candles=tuple(
            OverlayCandle(
                symbol=symbol, start_et=at(9, minute).astimezone(ET),
                open=10.0, high=11.0, low=9.0, close=10.5, volume=volume,
            )
            for minute, volume in zip(starts, volumes)
        ),
    )


def quote_event(minute: int, *, shares: bool = True, second: int = 0, volume_offset: int = 0, price_ranges=None) -> QuoteAcquisitionEvent:
    completed = at(9, minute, second)
    identity = str(minute) if not second else f"{minute}-{second}"
    scheduled = completed - timedelta(milliseconds=200)
    header = StoredAcquisition(
        acquisition_id=f"focus-{identity}", run_id="focus-fixture", channel="focus",
        channel_revision=0, session_date=DAY, slot_id=f"slot-{identity}",
        scheduled_at_utc=scheduled, dispatched_at_utc=scheduled,
        completed_at_utc=completed, request_count=1, batch_size=400,
        requested_symbol_count=2, unexpected_symbols=(), content_sha256="fixture",
    )
    return QuoteAcquisitionEvent(header, tuple(
        StoredQuoteObservation(
            acquisition_id=header.acquisition_id, channel="focus", channel_revision=0,
            scheduled_at_utc=scheduled, symbol=symbol, ordinal=index, status="quote",
            detail=None, schwab_batch_number=1, request_started_at_utc=scheduled,
            response_received_at_utc=completed,
            values={"quote_last_price": 10.25, "realtime": 1,
                    "quote_total_volume": 1000 + volume_offset + (minute - 31) * (100 if symbol == "AAA" else 200),
                    **({"shares_outstanding": denominator} if shares else {}),
                    **({"quote_open_price": price_ranges[symbol][0],
                        "quote_high_price": price_ranges[symbol][1],
                        "quote_low_price": price_ranges[symbol][2],
                        "quote_time_ms": int(completed.timestamp()*1000),
                        "regular_market_trade_time_ms": int(completed.timestamp()*1000)}
                       if price_ranges is not None else {})},
        )
        for index, (symbol, denominator) in enumerate((("AAA", 1_000_000), ("BBB", 500_000)))
    ))


def make_controller(
    *, shares: bool = True, candles: bool = True, gap: bool = False,
    live: bool = False, quote_events=None, overnight_fixture=False,
) -> QuoteDashboardReplayController:
    events = (
        MembershipRevisionEvent(SamplingHierarchyRevision(
            session_date=DAY, revision=0, effective_at=at(9, 30),
            uni_symbols=("AAA", "BBB"), focus_symbols=("AAA", "BBB"),
            hot_symbols=(), source="synthetic indicator test",
        )),
        *(quote_events if quote_events is not None else (
            quote_event(31, shares=shares), quote_event(36, shares=shares),
        )),
    )
    caches = {
        "AAA": source_cache("AAA", starts=(30, 40) if gap else (30, 35)),
        "BBB": source_cache("BBB", volumes=(2_000, 3_000)),
    }
    if overnight_fixture:
        caches = {
            "AAA": source_cache("AAA", starts=(25, 30), volumes=(12000, 100)),
            "BBB": source_cache("BBB", starts=(25, 30), volumes=(4000, 200)),
        }
        caches = {symbol: replace(cache, request_start_et=at(0, 0)) for symbol, cache in caches.items()}
    if live:
        caches["AAA"] = source_cache("AAA", volumes=(100,), starts=(30,), received=at(9, 35, 5))

    def projector(symbol: str) -> ObservationOverlayProjector:
        return ObservationOverlayProjector(
            cache=caches[symbol] if candles else None,
            symbol=symbol, session_date=DAY,
        )

    controller = QuoteDashboardReplayController(
        timeline=ReplayTimeline(DAY, len(events), events[0].available_at_utc, events[-1].available_at_utc),
        event_factory=lambda: iter(events),
        overlay_projector_factory=lambda: projector("AAA"),
        symbol_projector_factory=projector,
        overlay_end_at_utc=at(9, 45),
    )
    controller.seek(at(9, 35, 6) if live else at(9, 40))
    if live:
        controller.activate_live_readonly()
    return controller


def find_component(node, component_id):
    if isinstance(node, dict):
        if node.get("props", {}).get("id") == component_id:
            return node["props"]
        for value in node.values():
            found = find_component(value, component_id)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = find_component(value, component_id)
            if found is not None:
                return found
    return None


class FrozenDateTime(datetime):
    current = at(9, 35, 6)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


class TestIndicatorDashboard(unittest.TestCase):
    def app(self, controller, **kwargs):
        app = create_quote_dashboard(controller, indicator_session_bounds=BOUNDS, **kwargs)
        return app, app.server.test_client()

    def layout(self, client):
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def refresh(self, app, client, *, symbol="AAA", live=False, symbol_trigger=False, rolling_seconds=60, window_trigger=False):
        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if getattr(value["output"], "component_id", None) == "indicators-panel"
        )
        trigger = (
            "indicator-rolling-seconds.value" if window_trigger else
            "membership-selected-symbol.data" if symbol_trigger else
            "live-refresh-count.data" if live else "replay-clock.children"
        )
        values = {
            "membership-selected-symbol": symbol,
            "indicator-rolling-seconds": rolling_seconds,
            "live-refresh-count": {"event_count": 3, "refresh": 2},
            "replay-clock": "explicit test refresh",
        }
        response = client.post("/_dash-update-component", json={
            "output": key,
            "outputs": {"id": "indicators-panel", "property": "children"},
            "changedPropIds": [trigger],
            "inputs": [dict(item, value=values[item["id"]]) for item in callback["inputs"]],
            "state": [],
        })
        self.addCleanup(response.close)
        return response

    def test_quote_only_chart_radio_changes_percent_ticks_and_keeps_viewport(self):
        ranges = {"AAA": (10.0, 11.0, 9.0), "BBB": (20.0, 21.0, 19.0)}
        controller = make_controller(candles=False, quote_events=(
            quote_event(31, price_ranges=ranges), quote_event(36, price_ranges=ranges),
        ))
        app, client = self.app(controller)
        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "observation-overlay-chart"
                    and item.component_property == "figure" for item in value["output"])
        )
        original = controller.snapshot().applied_event_count
        viewport = None
        figures = []
        for units in ("price", "percent", "price"):
            values = {
                "replay-clock": "synthetic replay",
                "theme-preference": 0,
                **{f"observation-overlay-{tier}-size": "standard" for tier in ("uni", "focus", "hot")},
                **{f"observation-overlay-{tier}-opacity": 50 for tier in ("uni", "focus", "hot")},
                "observation-overlay-detailed-hover": [],
                "observation-overlay-shift-hover": False,
                "observation-overlay-units": units,
                "observation-overlay-reference": None,
                "observation-overlay-chart": {"yaxis.range": [9.5, 10.5]},
                "membership-selected-symbol": "AAA",
            }
            response = client.post("/_dash-update-component", json={
                "output": key,
                "outputs": [{"id": item.component_id, "property": item.component_property}
                            for item in callback["output"]],
                "changedPropIds": ["observation-overlay-units.value"],
                "inputs": [dict(item, value=values[item["id"]]) for item in callback["inputs"]],
                "state": [{"id": "theme-preference", "property": "data", "value": "dark"},
                          {"id": "observation-overlay-viewport", "property": "data", "value": viewport}],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            updates = response.get_json()["response"]
            figure = updates["observation-overlay-chart"]["figure"]
            figures.append(figure)
            viewport = updates["observation-overlay-viewport"]["data"]
            axis = figure["layout"]["yaxis"]
            self.assertEqual(axis["range"], [9.5, 10.5])
            self.assertEqual(axis["title"]["text"], "Change from reference" if units == "percent" else "Price")
            self.assertEqual(axis["tickmode"], "array" if units == "percent" else "auto")
            self.assertIn("provider-reported quote open", updates["observation-overlay-reference-label"]["children"])
            if units == "percent":
                self.assertIn("0%", axis["ticktext"])
            else:
                self.assertNotIn("ticktext", axis)
        self.assertEqual(figures[0]["layout"]["xaxis3"]["range"], figures[1]["layout"]["xaxis3"]["range"])
        self.assertEqual(figures[0]["layout"]["uirevision"], figures[2]["layout"]["uirevision"])
        self.assertEqual(controller.snapshot().applied_event_count, original)

    def test_historical_panel_displays_composed_value_and_receipt_model(self):
        controller = make_controller()
        app, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "0.03%")
        self.assertEqual(find_component(tree, "indicator-shares-outstanding")["children"], "1,000,000")
        self.assertIn("09:40:00 ET", find_component(tree, "indicator-volume-through")["children"])
        self.assertIn("13:01:00 ET", find_component(tree, "indicator-source-received")["children"])
        self.assertIn("Historical", find_component(tree, "indicator-mode")["children"])
        self.assertIn("does not reconstruct", json.dumps(tree))
        self.assertEqual(find_component(tree, "indicator-relative-volume-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-relative-volume-status")["children"], "Waiting")
        response = self.refresh(app, client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(find_component(response.get_json(), "indicator-turnover-value")["children"], "0.03%")

    def test_replay_seek_rebuilds_results_and_hides_future_completed_bars(self):
        controller = make_controller()
        app, client = self.app(controller)
        controller.seek(at(9, 34))
        before = self.refresh(app, client)
        self.assertEqual(before.status_code, 200)
        self.assertEqual(find_component(before.get_json(), "indicator-volume-value")["children"], "—")
        controller.seek(at(9, 35))
        first = self.refresh(app, client)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(find_component(first.get_json(), "indicator-volume-value")["children"], "100")
        self.assertEqual(find_component(first.get_json(), "indicator-turnover-value")["children"], "0.01%")
        self.assertIn("09:31:00 ET", find_component(first.get_json(), "indicator-shares-observed")["children"])
        controller.seek(at(9, 40))
        later = self.refresh(app, client)
        self.assertEqual(find_component(later.get_json(), "indicator-volume-value")["children"], "300")

    def test_symbol_switch_and_rejected_search_do_not_mix_indicator_inputs(self):
        controller = make_controller()
        app, client = self.app(controller)
        controller.select_overlay_symbol("BBB")
        switched = self.refresh(app, client, symbol="BBB", symbol_trigger=True)
        self.assertEqual(switched.status_code, 200)
        tree = switched.get_json()
        self.assertEqual(find_component(tree, "indicator-title")["children"], "Indicators · BBB")
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "5,000")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "1%")
        self.assertEqual(find_component(tree, "indicator-shares-outstanding")["children"], "500,000")
        rejected = self.refresh(app, client, symbol=None, symbol_trigger=True)
        self.assertEqual(rejected.status_code, 204)
        after = self.refresh(app, client, symbol=None)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(find_component(after.get_json(), "indicator-title")["children"], "Indicators · BBB")
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "BBB")

    def test_missing_shares_does_not_hide_valid_volume_or_display_zero_turnover(self):
        _, client = self.app(make_controller(shares=False))
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-turnover-status")["children"], "Not ready")
        self.assertEqual(find_component(tree, "indicator-shares-outstanding")["children"], "—")

    def test_quote_only_panel_explains_missing_volume_inputs(self):
        _, client = self.app(make_controller(candles=False))
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Waiting")
        self.assertEqual(find_component(tree, "indicator-shares-outstanding")["children"], "1,000,000")

    def test_sparse_coverage_is_visible_on_both_composed_outputs(self):
        controller = make_controller(gap=True)
        controller.seek(at(9, 45))
        _, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Ready")
        self.assertEqual(find_component(tree, "indicator-turnover-status")["children"], "Ready")
        self.assertIn("2 of 3", find_component(tree, "indicator-coverage")["children"])
        self.assertIn("1 omitted within acquired range", find_component(tree, "indicator-coverage")["children"])
        self.assertNotIn("latest expected interval", find_component(tree, "indicator-coverage")["children"])

    def test_live_refresh_uses_new_received_cache_and_explicit_evaluation_time(self):
        controller = make_controller(live=True)
        FrozenDateTime.current = at(9, 35, 6)
        with patch("mb_market_data.quote_dashboard.datetime", FrozenDateTime):
            app, client = self.app(controller, live_mode=True, live_refresh=lambda: (0, "fixture"))
            initial = self.layout(client)
            self.assertEqual(find_component(initial, "indicator-volume-value")["children"], "100")
            self.assertIn("Live", find_component(initial, "indicator-mode")["children"])
            FrozenDateTime.current = at(9, 40, 6)
            stale = self.refresh(app, client, live=True)
            self.assertIn("latest expected interval", find_component(stale.get_json(), "indicator-coverage")["children"])
            controller.install_live_ohlcv_cache(source_cache("AAA", received=at(9, 40, 5)))
            refreshed = self.refresh(app, client, live=True)
        self.assertEqual(refreshed.status_code, 200)
        tree = refreshed.get_json()
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "0.03%")
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Ready")
        self.assertIn("09:40:05 ET", find_component(tree, "indicator-source-received")["children"])
        self.assertIn("09:40:06 ET", find_component(tree, "indicator-evaluated-at")["children"])

    def test_unattached_indicator_workspace_matches_in_both_modes(self):
        from mb_market_data.overlay_stored_indicator_view import ROW_TARGETS
        for live in (False, True):
            with self.subTest(live=live), patch("mb_market_data.quote_dashboard.datetime", FrozenDateTime):
                controller = make_controller(live=live)
                options = dict(live_mode=True, live_refresh=lambda: (0, "fixture")) if live else {}
                app, client = self.app(controller, **options)
                tree = self.layout(client)
                workspace = find_component(tree, "indicator-workspace")
                self.assertIn("indicator-workspace-with-plot", workspace["className"])
                self.assertEqual([child["props"]["id"] for child in workspace["children"]],
                                 ["indicator-workspace-summary", "stored-indicator-plot-panel"])
                table = find_component(tree, "indicator-summary-table")
                rows = table["children"][1]["props"]["children"]
                self.assertEqual([r["props"]["data-indicator-target"] for r in rows],
                                 [ROW_TARGETS[str(n)] for n in range(1, 9)])
                self.assertEqual(find_component(tree, "stored-indicator-plot-target")["data"],ROW_TARGETS["3"])
                figure = find_component(tree, "stored-indicator-plot")["figure"]
                self.assertEqual(figure["data"], [])
                self.assertEqual(figure["layout"]["annotations"][0]["text"], "No indicator series attached.")
                self.assertEqual(find_component(tree, "stored-indicator-rolling-settings")["style"], {"display":"none"})
                self.assertEqual(find_component(tree, "indicator-rolling-seconds")["value"],60)
                self.assertIsNotNone(find_component(tree,"indicator-summary-3-value"))
                self.assertIsNone(find_component(tree,"stored-indicator-summary"))
                self.assertIn("stored-indicator-plot.figure",app.callback_map)

    def test_unattached_plot_and_definition_callbacks_in_both_modes(self):
        from mb_market_data.overlay_stored_indicator_view import ROW_TARGETS
        for live in (False, True):
            with self.subTest(live=live), patch("mb_market_data.quote_dashboard.datetime", FrozenDateTime):
                controller = make_controller(live=live)
                options = dict(live_mode=True, live_refresh=lambda: (0, "fixture")) if live else {}
                app, client = self.app(controller, **options)
                trigger = "live-refresh-count.data" if live else "replay-clock.children"
                callback = app.callback_map["stored-indicator-plot.figure"]
                self.assertIn(trigger.split(".")[0], [i["id"] for i in callback["inputs"]])
                self.assertNotIn("replay-clock" if live else "live-refresh-count",
                                 [i["id"] for i in callback["inputs"]])
                values = {"live-refresh-count":{"event_count":3,"refresh":2},
                          "replay-clock":"fixture", "membership-selected-symbol":"AAA",
                          "indicator-rolling-seconds":60, "theme-preference":"light",
                          "stored-indicator-plot-target":ROW_TARGETS["1"]}
                def refresh_plot(changed):
                    response = client.post("/_dash-update-component",json={
                        "output":"stored-indicator-plot.figure",
                        "outputs":{"id":"stored-indicator-plot","property":"figure"},
                        "changedPropIds":[changed],
                        "inputs":[dict(i,value=values[i["id"]]) for i in callback["inputs"]],
                        "state":[],
                    })
                    self.addCleanup(response.close)
                    self.assertEqual(response.status_code,200)
                    return response.get_json()["response"]["stored-indicator-plot"]["figure"]
                figure = refresh_plot("stored-indicator-plot-target.data")
                self.assertEqual(figure["data"],[])
                self.assertIn("#1",figure["layout"]["title"]["text"])
                self.assertEqual(figure["layout"]["yaxis"]["ticksuffix"],"%")
                self.assertEqual(figure["layout"]["annotations"][0]["text"],"No indicator series attached.")
                controller.select_overlay_symbol("BBB")
                values["membership-selected-symbol"]="BBB"
                self.assertIn(":BBB:",refresh_plot(trigger)["layout"]["uirevision"])
                key, definition = next((k,v) for k,v in app.callback_map.items()
                    if isinstance(v["output"],list) and any(
                        o.component_id=="stored-indicator-definition" for o in v["output"]))
                def refresh_definition(target):
                    values["stored-indicator-plot-target"]=target
                    response = client.post("/_dash-update-component",json={
                        "output":key,
                        "outputs":[{"id":o.component_id,"property":o.component_property} for o in definition["output"]],
                        "changedPropIds":["stored-indicator-plot-target.data"],
                        "inputs":[dict(i,value=values[i["id"]]) for i in definition["inputs"]],
                        "state":[],
                    })
                    self.addCleanup(response.close)
                    self.assertEqual(response.status_code,200)
                    return response.get_json()["response"]
                result = refresh_definition(ROW_TARGETS["1"])
                self.assertEqual(result["stored-indicator-rolling-settings"]["style"],{"display":"block"})
                self.assertIn("M₃₀",find_component(result,"stored-indicator-equation")["children"])
                self.assertIn("No indicator series attached",find_component(result,"stored-indicator-definition-note")["children"])
                result = refresh_definition(ROW_TARGETS["5"])
                self.assertEqual(result["stored-indicator-rolling-settings"]["style"],{"display":"none"})
                self.assertIn("M₃₀(t)",find_component(result,"stored-indicator-equation")["children"])

    def test_missing_session_bounds_remain_visible_as_not_ready(self):
        app = create_quote_dashboard(make_controller())
        tree = self.layout(app.server.test_client())
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Not ready")
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")

    def test_relative_volume_matches_replay_boundary_and_stale_tail(self):
        controller = make_controller()
        app, client = self.app(controller, indicator_baseline_lookup=lambda symbol, day: history_baseline(symbol))
        initial = self.layout(client)
        self.assertEqual(find_component(initial, "indicator-relative-volume-value")["children"], "1.50×")
        self.assertIn("200 shares · through 09:40 ET", find_component(initial, "indicator-history-median")["children"])
        self.assertIn("30 of 30", find_component(initial, "indicator-history-coverage")["children"])
        controller.seek(at(9, 35))
        earlier = self.refresh(app, client).get_json()
        self.assertEqual(find_component(earlier, "indicator-relative-volume-value")["children"], "2.00×")
        self.assertIn("09:35 ET", find_component(earlier, "indicator-history-median")["children"])
        controller.seek(at(9, 45))
        stale = self.refresh(app, client).get_json()
        self.assertEqual(find_component(stale, "indicator-relative-volume-value")["children"], "1.50×")
        self.assertEqual(find_component(stale, "indicator-relative-volume-status")["children"], "Partial data")
        self.assertIn("09:40:00 ET", find_component(stale, "indicator-relative-volume-through")["children"])

    def test_relative_volume_looks_up_the_successfully_selected_symbol(self):
        controller = make_controller()
        calls = []
        baselines = {"AAA": history_baseline(), "BBB": history_baseline("BBB", first=1000, second=2500)}

        def lookup(symbol, day):
            calls.append((symbol, day))
            return baselines[symbol]

        app, client = self.app(controller, indicator_baseline_lookup=lookup)
        controller.select_overlay_symbol("BBB")
        changed = self.refresh(app, client, symbol="BBB", symbol_trigger=True).get_json()
        self.assertEqual(find_component(changed, "indicator-relative-volume-value")["children"], "2.00×")
        self.assertIn("2,500 shares", find_component(changed, "indicator-history-median")["children"])
        self.assertEqual(calls[-1], ("BBB", DAY))
        rejected = self.refresh(app, client, symbol=None, symbol_trigger=True)
        self.assertEqual(rejected.status_code, 204)
        self.assertEqual(calls[-1], ("BBB", DAY))

    def test_incomplete_prior_history_reports_coverage_without_hiding_current_volume(self):
        app, client = self.app(
            make_controller(), indicator_baseline_lookup=lambda symbol, day: history_baseline(symbol, missing_second=True),
        )
        tree = self.refresh(app, client).get_json()
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(tree, "indicator-turnover-value")["children"], "0.03%")
        self.assertEqual(find_component(tree, "indicator-relative-volume-value")["children"], "—")
        self.assertIn("29 of 30", find_component(tree, "indicator-history-coverage")["children"])
        self.assertEqual(find_component(tree, "indicator-history-median")["children"], "Unavailable")
        self.assertIn("2026-11-25", json.dumps(tree))

    def test_history_read_error_isolated_and_recovers_on_refresh(self):
        controller = make_controller()
        available = False

        def lookup(symbol, day):
            if not available:
                raise ValueError("Saved source failed its integrity check")
            return history_baseline(symbol)

        app, client = self.app(controller, indicator_baseline_lookup=lookup)
        failed = self.layout(client)
        self.assertEqual(find_component(failed, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(failed, "indicator-relative-volume-status")["children"], "Not ready")
        self.assertIn("integrity check", find_component(failed, "indicator-relative-volume-reason")["children"])
        available = True
        recovered = self.refresh(app, client).get_json()
        self.assertEqual(find_component(recovered, "indicator-relative-volume-value")["children"], "1.50×")

    def test_quote_counter_cards_use_separate_basis_and_follow_selected_symbol(self):
        controller = make_controller(candles=False)
        app, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-quote-counter-volume-value")["children"], "500")
        self.assertEqual(find_component(tree, "indicator-quote-counter-turnover-value")["children"], "0.05%")
        self.assertIn("First recorded quote", find_component(tree, "indicator-quote-reference-kind")["children"])
        self.assertEqual(find_component(tree, "indicator-quote-reference-value")["children"], "1,000")
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-relative-volume-value")["children"], "—")
        controller.select_overlay_symbol("BBB")
        switched = self.refresh(app, client, symbol="BBB", symbol_trigger=True).get_json()
        self.assertEqual(find_component(switched, "indicator-quote-counter-volume-value")["children"], "1,000")
        self.assertEqual(find_component(switched, "indicator-quote-counter-turnover-value")["children"], "0.2%")

    def test_rolling_window_control_uses_recorded_receipts_not_candle_history(self):
        app, client = self.app(make_controller(candles=False), indicator_baseline_lookup=lambda symbol, day: history_baseline(symbol))
        initial = self.layout(client)
        self.assertEqual(find_component(initial, "indicator-rolling-seconds")["value"], 60)
        self.assertEqual(find_component(initial, "indicator-rolling-quote-volume-value")["children"], "—")
        changed = self.refresh(app, client, rolling_seconds=300, window_trigger=True)
        self.assertEqual(changed.status_code, 200)
        tree = changed.get_json()
        self.assertEqual(find_component(tree, "indicator-rolling-quote-volume-value")["children"], "500")
        self.assertEqual(find_component(tree, "indicator-rolling-actual-span")["children"], "300.000 seconds")
        self.assertIn("no compatible quote-counter", find_component(tree, "indicator-rolling-normalization")["children"])
        self.assertEqual(find_component(tree, "indicator-rolling-quote-daily-ratio-value")["children"], "—")
        self.assertIn("shortened target", find_component(tree, "indicator-rolling-quote-daily-ratio-reason")["children"])
        self.assertEqual(find_component(tree, "indicator-quote-counter-volume-value")["children"], "500")

    def test_mixed_basis_ratio_displayed_as_percent_without_current_candles(self):
        app = create_quote_dashboard(
            make_controller(candles=False), indicator_session_bounds=(at(9, 30), at(16, 0)),
            indicator_baseline_lookup=lambda symbol, day: full_day_history_baseline(symbol),
        )
        client = app.server.test_client()
        tree = self.refresh(app, client, rolling_seconds=300, window_trigger=True).get_json()
        self.assertEqual(find_component(tree, "indicator-rolling-quote-volume-value")["children"], "500")
        self.assertEqual(find_component(tree, "indicator-rolling-quote-daily-ratio-value")["children"], "5%")
        self.assertEqual(find_component(tree, "indicator-rolling-daily-median")["children"], "10,000")
        self.assertIn("mixed-basis approximation", find_component(tree, "indicator-rolling-normalization")["children"])
        self.assertEqual(find_component(tree, "indicator-relative-volume-value")["children"], "—")


    def test_expanding_opening_panel_shows_partial_value_and_actual_duration(self):
        controller = make_controller(candles=False, quote_events=(
            quote_event(30, second=1), quote_event(30, second=30, volume_offset=500),
        ))
        controller.seek(at(9, 30, 30))
        app = create_quote_dashboard(
            controller, indicator_session_bounds=(at(9, 30), at(16, 0)),
            indicator_baseline_lookup=lambda symbol, day: full_day_history_baseline(symbol),
        )
        client = app.server.test_client()
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-rolling-quote-volume-value")["children"], "500")
        self.assertEqual(find_component(tree, "indicator-rolling-quote-daily-ratio-value")["children"], "5%")
        self.assertEqual(find_component(tree, "indicator-rolling-quote-daily-ratio-status")["children"], "Partial data")
        self.assertEqual(find_component(tree, "indicator-rolling-actual-span")["children"], "29.000 seconds")
        self.assertIn("First-observation expansion", find_component(tree, "indicator-rolling-window-mode")["children"])
        controller.seek(at(9, 30, 1))
        earlier = self.refresh(app, client).get_json()
        self.assertEqual(find_component(earlier, "indicator-rolling-quote-volume-status")["children"], "Waiting")
        self.assertEqual(find_component(earlier, "indicator-rolling-quote-daily-ratio-value")["children"], "—")


    def test_price_ranges_follow_shared_symbol_and_backward_seek_without_candles(self):
        controller = make_controller(candles=False, quote_events=(
            quote_event(31, price_ranges={"AAA": (10, 11, 9), "BBB": (20, 21, 18)}),
            quote_event(36, price_ranges={"AAA": (10, 13, 8), "BBB": (20, 24, 18)}),
        ))
        controller.seek(at(9, 36))
        app, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-range-value")["children"], "50%")
        self.assertEqual(find_component(tree, "indicator-p-range-value")["children"], "30%")
        self.assertEqual(find_component(tree, "indicator-n-range-value")["children"], "20%")
        self.assertEqual(find_component(tree, "indicator-range-status")["children"], "Ready")
        self.assertIn("experimental", find_component(tree, "indicator-range-reason")["children"].lower())
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")
        controller.select_overlay_symbol("BBB")
        switched = self.refresh(app, client, symbol="BBB", symbol_trigger=True).get_json()
        self.assertEqual(find_component(switched, "indicator-range-value")["children"], "30%")
        self.assertEqual(find_component(switched, "indicator-p-range-value")["children"], "20%")
        self.assertEqual(find_component(switched, "indicator-n-range-value")["children"], "10%")
        controller.seek(at(9, 31))
        earlier = self.refresh(app, client, symbol="BBB").get_json()
        self.assertEqual(find_component(earlier, "indicator-range-value")["children"], "15%")

    def test_price_range_cards_do_not_fabricate_missing_open(self):
        _, client = self.app(make_controller(candles=False))
        tree = self.layout(client)
        for key in ("range", "p-range", "n-range"):
            self.assertEqual(find_component(tree, f"indicator-{key}-value")["children"], "—")
        self.assertNotIn("shares outstanding", find_component(tree, "indicator-range-through")["children"])


    def test_overnight_card_available_before_regular_candle_and_shared_selection(self):
        controller = make_controller(overnight_fixture=True)
        controller.seek(at(9, 31))
        app, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-overnight-turnover-value")["children"], "1.2%")
        self.assertEqual(find_component(tree, "indicator-overnight-volume-value")["children"], "12,000")
        self.assertEqual(find_component(tree, "indicator-overnight-turnover-status")["children"], "Ready")
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")
        self.assertIn("1 returned / 114 supported / 114 expected", find_component(tree, "indicator-overnight-coverage")["children"])
        controller.select_overlay_symbol("BBB")
        switched = self.refresh(app, client, symbol="BBB", symbol_trigger=True).get_json()
        self.assertEqual(find_component(switched, "indicator-overnight-turnover-value")["children"], "0.8%")
        self.assertEqual(find_component(switched, "indicator-overnight-volume-value")["children"], "4,000")

    def test_overnight_card_unknown_without_candles(self):
        _, client = self.app(make_controller(candles=False))
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-overnight-turnover-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-overnight-volume-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-overnight-turnover-status")["children"], "Waiting")


    def test_compact_summary_contains_all_eight_and_keeps_details_collapsed(self):
        _, client = self.app(make_controller(overnight_fixture=True))
        tree = self.layout(client)
        summary = find_component(tree, "indicator-summary-table")
        self.assertIsNotNone(summary)
        for number in range(1, 9):
            self.assertIsNotNone(find_component(summary, f"indicator-summary-{number}-value"))
            self.assertIsNotNone(find_component(summary, f"indicator-summary-{number}-status"))
            self.assertIsNotNone(find_component(summary, f"indicator-summary-{number}-through"))
        self.assertEqual(find_component(summary, "indicator-summary-2-value")["children"], "1.2%")
        self.assertEqual(find_component(summary, "indicator-summary-3-value")["children"], "100 shares")
        self.assertEqual(find_component(summary, "indicator-summary-3-through")["children"], "09:35:00")
        detailed = find_component(tree, "indicator-full-details")
        self.assertFalse(detailed.get("open", False))
        self.assertEqual(find_component(detailed, "indicator-overnight-volume-value")["children"], "12,000")
        self.assertFalse(find_component(tree, "indicator-auxiliary-summary").get("open", False))
        self.assertIsNotNone(find_component(tree, "indicator-summary-3a-value"))

    def test_compact_copy_snapshot_follows_symbol_and_evaluation_boundary(self):
        controller = make_controller(overnight_fixture=True)
        app, client = self.app(controller)
        initial = self.layout(client)
        copied = find_component(initial, "indicator-copy-snapshot")["content"]
        self.assertIn("INDICATOR SNAPSHOT | AAA |", copied)
        self.assertIn("2 | Overnight share turnover | 1.2% | Ready", copied)
        self.assertIn("Overnight volume: 12,000", copied)
        self.assertIn("Shares outstanding: 1,000,000", copied)
        controller.select_overlay_symbol("BBB")
        controller.seek(at(9, 35))
        tree = self.refresh(app, client, symbol="BBB", symbol_trigger=True).get_json()
        copied = find_component(tree, "indicator-copy-snapshot")["content"]
        self.assertIn("INDICATOR SNAPSHOT | BBB |", copied)
        self.assertIn("Evaluated ET: 2026-11-27T09:35:00", copied)
        self.assertIn("2 | Overnight share turnover | 0.8% | Ready", copied)
        self.assertIn("Overnight volume: 4,000", copied)
        self.assertNotIn("Overnight volume: 12,000", copied)

    def test_compact_summary_percent_conversion_and_unknown_quality(self):
        controller = make_controller(candles=False)
        app = create_quote_dashboard(
            controller, indicator_session_bounds=(at(9, 30), at(16, 0)),
            indicator_baseline_lookup=lambda symbol, day: full_day_history_baseline(symbol),
        )
        client = app.server.test_client()
        # The fixture seeks to 09:40 with its latest quote at 09:36.
        # A valid five-minute counter delta remains displayable but stale.
        response = self.refresh(app, client, rolling_seconds=300, window_trigger=True)
        self.assertEqual(response.status_code, 200)
        tree = response.get_json()
        self.assertEqual(find_component(tree, "indicator-summary-1-value")["children"], "5%")
        self.assertEqual(find_component(tree, "indicator-summary-1-status")["children"], "Partial data")
        self.assertEqual(find_component(tree, "indicator-rolling-quote-daily-ratio-status")["children"], "Partial data")
        self.assertIn("Latest receipt is more than 5 seconds old",
                      find_component(tree, "indicator-summary-1-status")["title"])
        self.assertEqual(find_component(tree, "indicator-summary-2-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-summary-2-status")["children"], "Waiting")
        copied = find_component(tree, "indicator-copy-snapshot")["content"]
        self.assertIn("1 | Short-term normalized volume | 5% | Partial data", copied)
        self.assertIn("Latest receipt is more than 5 seconds old", copied)
        self.assertIn("Experimental: #1 mixed quote/candle basis", copied)

        # Seek to the same latest receipt: arithmetic unchanged, quality Ready.
        controller.seek(at(9, 36))
        response = self.refresh(app, client, rolling_seconds=300, window_trigger=True)
        self.assertEqual(response.status_code, 200)
        fresh = response.get_json()
        self.assertEqual(find_component(fresh, "indicator-summary-1-value")["children"], "5%")
        self.assertEqual(find_component(fresh, "indicator-summary-1-status")["children"], "Ready")
        self.assertEqual(find_component(fresh, "indicator-rolling-quote-daily-ratio-status")["children"], "Ready")
        self.assertIn("1 | Short-term normalized volume | 5% | Ready",
                      find_component(fresh, "indicator-copy-snapshot")["content"])

    def test_mismatched_history_does_not_display_another_symbols_median(self):
        _, client = self.app(
            make_controller(), indicator_baseline_lookup=lambda symbol, day: history_baseline("BBB"),
        )
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "300")
        self.assertEqual(find_component(tree, "indicator-relative-volume-value")["children"], "—")
        self.assertEqual(find_component(tree, "indicator-history-median")["children"], "Unavailable")


if __name__ == "__main__":
    unittest.main()
