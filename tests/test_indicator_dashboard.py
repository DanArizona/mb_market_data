"""Exercise the indicator panel through real Dash layout and callback responses."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from mb_market_data.observation_overlay import (
    ObservationOverlayOHLCVCache,
    ObservationOverlayProjector,
    OverlayCandle,
)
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


def quote_event(minute: int, *, shares: bool = True) -> QuoteAcquisitionEvent:
    completed = at(9, minute)
    scheduled = completed - timedelta(milliseconds=200)
    header = StoredAcquisition(
        acquisition_id=f"focus-{minute}", run_id="focus-fixture", channel="focus",
        channel_revision=0, session_date=DAY, slot_id=f"slot-{minute}",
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
            values={"quote_last_price": 10.25, **(
                {"shares_outstanding": denominator} if shares else {}
            )},
        )
        for index, (symbol, denominator) in enumerate((("AAA", 1_000_000), ("BBB", 500_000)))
    ))


def make_controller(
    *, shares: bool = True, candles: bool = True, gap: bool = False,
    live: bool = False,
) -> QuoteDashboardReplayController:
    events = (
        MembershipRevisionEvent(SamplingHierarchyRevision(
            session_date=DAY, revision=0, effective_at=at(9, 30),
            uni_symbols=("AAA", "BBB"), focus_symbols=("AAA", "BBB"),
            hot_symbols=(), source="synthetic indicator test",
        )),
        quote_event(31, shares=shares),
        quote_event(36, shares=shares),
    )
    caches = {
        "AAA": source_cache("AAA", starts=(30, 40) if gap else (30, 35)),
        "BBB": source_cache("BBB", volumes=(2_000, 3_000)),
    }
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

    def refresh(self, app, client, *, symbol="AAA", live=False, symbol_trigger=False):
        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if getattr(value["output"], "component_id", None) == "indicators-panel"
        )
        trigger = (
            "membership-selected-symbol.data" if symbol_trigger else
            "live-refresh-count.data" if live else "replay-clock.children"
        )
        values = {
            "membership-selected-symbol": symbol,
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

    def test_incomplete_coverage_is_visible_on_both_composed_outputs(self):
        controller = make_controller(gap=True)
        controller.seek(at(9, 45))
        _, client = self.app(controller)
        tree = self.layout(client)
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Partial data")
        self.assertEqual(find_component(tree, "indicator-turnover-status")["children"], "Partial data")
        self.assertIn("2 of 3", find_component(tree, "indicator-coverage")["children"])
        self.assertIn("1 internal gap", find_component(tree, "indicator-coverage")["children"])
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

    def test_missing_session_bounds_remain_visible_as_not_ready(self):
        app = create_quote_dashboard(make_controller())
        tree = self.layout(app.server.test_client())
        self.assertEqual(find_component(tree, "indicator-volume-status")["children"], "Not ready")
        self.assertEqual(find_component(tree, "indicator-volume-value")["children"], "—")


if __name__ == "__main__":
    unittest.main()
