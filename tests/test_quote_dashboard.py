from __future__ import annotations

import hashlib
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from threading import Event
from typing import Any

from mb_market_data.observation_overlay import (
    ET as OVERLAY_ET,
    MembershipBand,
    ObservationOverlayOHLCVCache,
    ObservationOverlayProjector,
    OverlayCandle,
)
from mb_market_data.quote_dashboard import (
    _column_definitions,
    _overlay_point_style,
    _parse_seek_time_utc,
    create_quote_dashboard,
)
from mb_market_data.quote_dashboard_replay import (
    QuoteDashboardReplayController,
)
from mb_market_data.quote_journal_replay import (
    ChannelRevisionEvent,
    MembershipRevisionEvent,
    ReplayTimeline,
)
from mb_market_data.quote_observation_store import SamplingChannelRevision
from mb_market_data.sampling_membership import SamplingHierarchyRevision

SESSION_DATE = date(2026, 9, 11)


def single_event_controller() -> QuoteDashboardReplayController:
    available_at = datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc)
    event = ChannelRevisionEvent(
        SamplingChannelRevision(
            channel="uni",
            session_date=SESSION_DATE,
            revision=0,
            effective_at=available_at,
            symbols=("SPY",),
            source="unit-test",
        )
    )
    return QuoteDashboardReplayController(
        timeline=ReplayTimeline(
            SESSION_DATE,
            1,
            available_at,
            available_at,
        ),
        event_factory=lambda: iter((event,)),
    )


def two_event_controller() -> QuoteDashboardReplayController:
    first = datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc)
    events = (
        ChannelRevisionEvent(
            SamplingChannelRevision(
                channel="uni",
                session_date=SESSION_DATE,
                revision=0,
                effective_at=first,
                symbols=("SPY",),
                source="unit-test",
            )
        ),
        ChannelRevisionEvent(
            SamplingChannelRevision(
                channel="focus",
                session_date=SESSION_DATE,
                revision=0,
                effective_at=first.replace(second=10),
                symbols=("AAPL",),
                source="unit-test",
            )
        ),
    )
    return QuoteDashboardReplayController(
        timeline=ReplayTimeline(
            SESSION_DATE,
            len(events),
            events[0].available_at_utc,
            events[-1].available_at_utc,
        ),
        event_factory=lambda: iter(events),
    )


def overlay_controller() -> QuoteDashboardReplayController:
    available_at = datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc)
    event = MembershipRevisionEvent(
        SamplingHierarchyRevision(
            session_date=SESSION_DATE,
            revision=0,
            effective_at=available_at,
            uni_symbols=("SPY",),
            focus_symbols=("SPY",),
            hot_symbols=(),
            source="unit-test",
        )
    )
    cache = ObservationOverlayOHLCVCache(
        symbol="SPY",
        session_date=SESSION_DATE,
        provider="Schwab",
        source="unit-test",
        acquired_at_utc=available_at + timedelta(hours=8),
        request_start_et=datetime(2026, 9, 11, 0, 0, tzinfo=OVERLAY_ET),
        request_end_et=datetime(2026, 9, 11, 16, 5, tzinfo=OVERLAY_ET),
        source_payload_sha256="a" * 64,
        candles=(
            OverlayCandle(
                symbol="SPY",
                start_et=datetime(2026, 9, 11, 9, 25, tzinfo=OVERLAY_ET),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=10_000,
            ),
        ),
    )
    return QuoteDashboardReplayController(
        timeline=ReplayTimeline(
            SESSION_DATE,
            1,
            available_at,
            available_at,
        ),
        event_factory=lambda: iter((event,)),
        overlay_projector_factory=lambda: ObservationOverlayProjector(
            cache=cache,
            symbol=cache.symbol,
            session_date=SESSION_DATE,
        ),
    )


def three_tier_controller(*, with_overlay: bool = False) -> QuoteDashboardReplayController:
    available_at = datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc)
    event = MembershipRevisionEvent(
        SamplingHierarchyRevision(
            session_date=SESSION_DATE,
            revision=0,
            effective_at=available_at,
            uni_symbols=("AAA", "BBB", "CCC"),
            focus_symbols=("BBB", "CCC"),
            hot_symbols=("CCC",),
            source="unit-test",
        )
    )
    return QuoteDashboardReplayController(
        timeline=ReplayTimeline(SESSION_DATE, 1, available_at, available_at),
        event_factory=lambda: iter((event,)),
        overlay_projector_factory=(
            lambda: ObservationOverlayProjector(
                cache=None, symbol="AAA", session_date=SESSION_DATE,
            )
        ) if with_overlay else None,
        symbol_projector_factory=(
            lambda symbol: ObservationOverlayProjector(
                cache=None, symbol=symbol, session_date=SESSION_DATE,
            )
        ) if with_overlay else None,
    )


def replay_callback_payload(
    app: Any,
    *,
    changed_prop_id: str,
    rendered_event_count: int,
    seek_time: str | None = None,
    speed: float = 60,
) -> tuple[str, dict[str, Any]]:
    callback_key, callback = next(
        (key, value)
        for key, value in app.callback_map.items()
        if any(item["id"] == "replay-toggle" for item in value["inputs"])
    )
    outputs = [
        {
            "id": item.component_id,
            "property": item.component_property,
        }
        for item in callback["output"]
    ]
    inputs = [
        {
            "id": "replay-toggle",
            "property": "n_clicks",
            "value": 1 if changed_prop_id == "replay-toggle.n_clicks" else None,
        },
        {
            "id": "replay-step",
            "property": "n_clicks",
            "value": 1 if changed_prop_id == "replay-step.n_clicks" else None,
        },
        {
            "id": "replay-restart",
            "property": "n_clicks",
            "value": 1 if changed_prop_id == "replay-restart.n_clicks" else None,
        },
        {
            "id": "replay-seek",
            "property": "n_clicks",
            "value": 1 if changed_prop_id == "replay-seek.n_clicks" else None,
        },
        {
            "id": "replay-tick",
            "property": "n_intervals",
            "value": 0,
        },
        {
            "id": "replay-speed",
            "property": "value",
            "value": speed,
        },
    ]
    return callback_key, {
        "output": callback_key,
        "outputs": outputs,
        "changedPropIds": [changed_prop_id],
        "inputs": inputs,
        "state": [
            {
                "id": "rendered-event-count",
                "property": "data",
                "value": rendered_event_count,
            },
            {
                "id": "replay-seek-time",
                "property": "value",
                "value": seek_time,
            },
        ],
    }


class TestQuoteDashboard(unittest.TestCase):
    def test_membership_browsing_is_read_only_and_old_tables_live_in_monitor(self) -> None:
        controller = overlay_controller()
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)

        def find_id(node: Any, identifier: str) -> Any:
            if isinstance(node, dict):
                if node.get("props", {}).get("id") == identifier:
                    return node
                for value in node.values():
                    result = find_id(value, identifier)
                    if result is not None:
                        return result
            elif isinstance(node, list):
                for child in node:
                    result = find_id(child, identifier)
                    if result is not None:
                        return result
            return None

        tabs = find_id(response.get_json(), "dashboard-tabs")
        self.assertIsNotNone(tabs)
        by_value = {tab["props"]["value"]: tab for tab in tabs["props"]["children"]}
        membership = by_value["membership"]
        monitor = by_value["monitor"]
        self.assertIsNotNone(find_id(membership, "membership-symbol-inspector"))
        self.assertIsNotNone(find_id(membership, "membership-focus-grid"))
        self.assertIsNotNone(find_id(membership, "membership-uni-grid"))
        self.assertIsNotNone(find_id(membership, "membership-hot-grid"))
        self.assertIsNone(find_id(membership, "market-state-grid"))
        self.assertIsNone(find_id(membership, "channel-grid"))
        self.assertIsNotNone(find_id(monitor, "market-state-grid"))
        self.assertIsNotNone(find_id(monitor, "channel-grid"))
        self.assertIn("monitor-channel-grid", find_id(monitor, "channel-grid")["props"]["className"])
        self.assertEqual(find_id(monitor, "market-state-grid")["props"]["style"]["height"], "min(52vh, 620px)")
        self.assertEqual(
            [row["symbol"] for row in find_id(membership, "membership-focus-grid")["props"]["rowData"]],
            ["SPY"],
        )
        self.assertEqual(find_id(membership, "membership-uni-grid")["props"]["rowData"], [])
        for tier in ("uni", "focus", "hot"):
            self.assertEqual(find_id(membership, f"membership-{tier}-grid")["props"]["selectedRows"], [])
        self.assertIn("READ-ONLY", json.dumps(membership))
        self.assertIn("status unknown", json.dumps(membership))

    def test_find_activity_owns_lookup_and_compact_grids_retain_symbol_identity(self) -> None:
        def find_id(node: Any, identifier: str) -> Any:
            if isinstance(node, dict):
                if node.get("props", {}).get("id") == identifier:
                    return node
                for child in node.values():
                    found = find_id(child, identifier)
                    if found is not None:
                        return found
            elif isinstance(node, list):
                for child in node:
                    found = find_id(child, identifier)
                    if found is not None:
                        return found
            return None

        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        self.assertEqual(layout.status_code, 200)
        tree = layout.get_json()
        find = find_id(tree, "sidebar-find")
        graph = find_id(tree, "sidebar-graph")
        self.assertIsNotNone(find_id(find, "observation-overlay-symbol"))
        self.assertIsNotNone(find_id(find, "observation-overlay-symbol-apply"))
        self.assertIsNone(find_id(graph, "observation-overlay-symbol"))
        self.assertIsNotNone(find_id(graph, "observation-overlay-units"))
        self.assertIsNotNone(find_id(tree, "membership-search-symbol"))
        self.assertEqual(layout.data.count(b'"id":"observation-overlay-symbol"'), 1)
        button = find_id(tree, "activity-find")
        self.assertIn("find_icon_8db0c2.webp", json.dumps(button))
        self.assertEqual(button["props"]["aria-label"], "Find")
        icon = client.get("/assets/find_icon_8db0c2.webp")
        self.addCleanup(icon.close)
        self.assertEqual(icon.status_code, 200)
        self.assertEqual(hashlib.sha256(icon.data).hexdigest(),
                         "b9ccbe8eeaf43c28ca7493d6a7c61f78b2ee07bdf8c33b6ac1fed2ff425fd727")
        for tier in ("uni", "focus", "hot"):
            grid = find_id(tree, f"membership-{tier}-grid")["props"]
            self.assertEqual([col["field"] for col in grid["columnDefs"]], ["symbol", "last_price"])
            self.assertFalse(grid["defaultColDef"]["filter"])
            self.assertFalse(grid["defaultColDef"]["floatingFilter"])
            self.assertEqual(grid["dashGridOptions"]["getRowId"], {"function": "params.data.symbol"})
            self.assertFalse(grid["columnDefs"][0]["rowDrag"])
        # Selecting the Find activity changes only panel visibility.
        before = controller.snapshot().applied_event_count
        callback = app.callback_map["activity-section.data"]
        response = client.post("/_dash-update-component", json={
            "output": "activity-section.data",
            "outputs": {"id": "activity-section", "property": "data"},
            "inputs": [
                dict(item, value=1 if item["id"] == "activity-find" else None)
                for item in callback["inputs"]
            ],
            "state": [{"id": "activity-section", "property": "data", "value": "graph"}],
            "changedPropIds": ["activity-find.n_clicks"],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["response"]["activity-section"]["data"], "find")
        key, callback = next(
            (key, item) for key, item in app.callback_map.items()
            if any(value["id"] == "activity-section" for value in item["inputs"])
        )
        displayed = client.post("/_dash-update-component", json={
            "output": key,
            "outputs": [
                {"id": out.component_id, "property": out.component_property}
                for out in callback["output"]
            ],
            "inputs": [{"id": "activity-section", "property": "data", "value": "find"}],
            "state": [],
            "changedPropIds": ["activity-section.data"],
        })
        self.addCleanup(displayed.close)
        self.assertEqual(displayed.status_code, 200)
        updates = displayed.get_json()["response"]
        self.assertEqual(updates["sidebar-find"]["style"], {"display": "block"})
        self.assertEqual(updates["sidebar-graph"]["style"], {"display": "none"})
        self.assertIn("activity-button-selected", updates["activity-find"]["className"])
        self.assertEqual(controller.snapshot().applied_event_count, before)

    def test_find_tier_list_uses_effective_exclusive_roster(self) -> None:
        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        key, callback = next((k,v) for k,v in app.callback_map.items()
            if isinstance(v["output"],list)
            and any(o.component_id=="find-membership-grid" and o.component_property=="rowData"
                    for o in v["output"]))
        records = {"uni":[{"symbol":"AAA","last_price":10}],
                   "focus":[{"symbol":"BBB"}],"hot":[{"symbol":"CCC"}]}
        def refresh(tier,selected="AAA",previous=None,selection=None):
            values = {("find-membership-tier","value"):tier,
                      ("membership-selected-symbol","data"):selected,
                      ("find-membership-grid","rowData"):previous,
                      ("find-membership-grid","selectedRows"):selection}
            values.update({(f"membership-{t}-grid","rowData"):rows for t,rows in records.items()})
            response = client.post("/_dash-update-component",json={
                "output":key,
                "outputs":[{"id":o.component_id,"property":o.component_property} for o in callback["output"]],
                "changedPropIds":["find-membership-tier.value"],
                "inputs":[dict(i,value=values.get((i["id"],i["property"]))) for i in callback["inputs"]],
                "state":[dict(i,value=values.get((i["id"],i["property"]))) for i in callback["state"]],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code,200)
            return response.get_json()["response"]
        self.assertEqual(refresh("uni")["find-membership-grid"]["rowData"],[{"symbol":"AAA"}])
        hot = refresh("hot","CCC")
        self.assertEqual(hot["find-membership-grid"]["rowData"],[{"symbol":"CCC"}])
        self.assertEqual(hot["find-membership-grid"]["selectedRows"],{"ids":["CCC"]})
        self.assertEqual(refresh("focus")["find-membership-grid"]["selectedRows"],[])
        records["hot"] = []
        self.assertEqual(refresh("hot")["find-membership-grid"]["rowData"],[])
        self.assertEqual(refresh("hot")["find-membership-count"]["children"],"0 symbols")
        self.assertEqual(controller.snapshot().observation_overlay.symbol,"AAA")
        self.assertEqual(controller.snapshot().applied_event_count,1)

    def test_find_ticker_click_uses_shared_selection_callback(self) -> None:
        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        key, callback = next((k,v) for k,v in app.callback_map.items()
            if isinstance(v["output"],list)
            and any(o.component_id=="membership-selected-symbol" for o in v["output"]))
        response = client.post("/_dash-update-component",json={
            "output":key,
            "outputs":[{"id":o.component_id,"property":o.component_property} for o in callback["output"]],
            "changedPropIds":["find-membership-grid.cellClicked"],
            "inputs":[dict(i,value={"rowId":"CCC","colId":"symbol"} if i["id"]=="find-membership-grid"
                           else None) for i in callback["inputs"]],
            "state":[dict(i,value=None) for i in callback["state"]],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code,200)
        updates = response.get_json()["response"]
        self.assertEqual(updates["membership-selected-symbol"]["data"],"CCC")
        self.assertEqual(updates["membership-hot-grid"]["selectedRows"],{"ids":["CCC"]})
        self.assertEqual(updates["observation-overlay-symbol"]["value"],"CCC")
        self.assertEqual(controller.snapshot().observation_overlay.symbol,"CCC")
        self.assertEqual(controller.snapshot().applied_event_count,1)

    def test_find_side_panel_works_without_chart_evidence(self) -> None:
        controller = three_tier_controller()
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "membership-selected-symbol" for item in value["output"])
        )
        response = client.post("/_dash-update-component", json={
            "output": key,
            "outputs": [
                {"id": item.component_id, "property": item.component_property}
                for item in callback["output"]
            ],
            "changedPropIds": ["observation-overlay-symbol.n_submit"],
            "inputs": [
                dict(item, value=1 if item["id"] == "observation-overlay-symbol" else None)
                for item in callback["inputs"]
            ],
            "state": [
                dict(item, value="ccc" if item["id"] == "observation-overlay-symbol" else None)
                for item in callback["state"]
            ],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        updates = response.get_json()["response"]
        self.assertEqual(updates["membership-selected-symbol"]["data"], "CCC")
        self.assertEqual(updates["membership-hot-grid"]["selectedRows"], {"ids": ["CCC"]})
        self.assertEqual(updates["membership-search-symbol"]["value"], "CCC")
        self.assertEqual(updates["observation-overlay-symbol"]["value"], "CCC")
        self.assertIsNone(controller.snapshot().observation_overlay)
        self.assertEqual(controller.snapshot().state.channel_revisions["hot"].revision, 0)

    def test_clicking_membership_symbol_selects_exactly_one_grid_and_inspector(self) -> None:
        controller = three_tier_controller()
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        callback_key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "membership-selected-symbol" for item in value["output"])
        )
        self.assertEqual(
            [(item["id"], item["property"]) for item in callback["inputs"][:3]],
            [(f"membership-{tier}-grid", "cellClicked") for tier in ("uni", "focus", "hot")],
        )
        self.assertIn(
            ("membership-find-button", "n_clicks"),
            [(item["id"], item["property"]) for item in callback["inputs"]],
        )

        for clicked_tier, symbol in (("focus", "BBB"), ("hot", "CCC"), ("uni", "AAA")):
            response = client.post("/_dash-update-component", json={
                "output": callback_key,
                "outputs": [
                    {"id": item.component_id, "property": item.component_property}
                    for item in callback["output"]
                ],
                "changedPropIds": [f"membership-{clicked_tier}-grid.cellClicked"],
                "inputs": [
                    {"id": item["id"], "property": item["property"],
                     "value": {"rowId": symbol, "colId": "symbol"}
                     if item["id"] == f"membership-{clicked_tier}-grid" else None}
                    for item in callback["inputs"]
                ],
                "state": [
                    {"id": item["id"], "property": item["property"], "value": None}
                    for item in callback["state"]
                ],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            updates = response.get_json()["response"]
            self.assertEqual(updates["membership-selected-symbol"]["data"], symbol)
            for tier in ("uni", "focus", "hot"):
                self.assertEqual(
                    updates[f"membership-{tier}-grid"]["selectedRows"],
                    {"ids": [symbol]} if tier == clicked_tier else [],
                )
        # Only the browser selection changes. A click does not publish a revision.
        self.assertEqual(controller.snapshot().state.channel_revisions["focus"].revision, 0)

    def test_readonly_find_graph_and_membership_share_one_selected_symbol(self) -> None:
        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        self.assertEqual(layout.status_code, 200)
        self.assertIn(b'"id":"membership-search-symbol"', layout.data)
        self.assertIn(b'"id":"observation-overlay-symbol"', layout.data)
        self.assertIn(b'"id":"observation-overlay-search-status"', layout.data)
        self.assertNotIn(b'"id":"operator-confirm-button"', layout.data)
        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "membership-selected-symbol" for item in value["output"])
        )

        def select(trigger: str, *, search: str | None = None, graph: str | None = None) -> dict:
            def incoming(item: dict[str, Any]) -> Any:
                pair = (item["id"], item["property"])
                if pair == ("membership-search-symbol", "value"):
                    return search
                if pair == ("observation-overlay-symbol", "value"):
                    return graph
                if pair == ("membership-selected-symbol", "data"):
                    return controller.snapshot().observation_overlay.symbol
                return (1 if f"{pair[0]}.{pair[1]}" == trigger else None)

            response = client.post("/_dash-update-component", json={
                "output": key,
                "outputs": [
                    {"id": item.component_id, "property": item.component_property}
                    for item in callback["output"]
                ],
                "changedPropIds": [trigger],
                "inputs": [
                    {"id": item["id"], "property": item["property"], "value": incoming(item)}
                    for item in callback["inputs"]
                ],
                "state": [
                    {"id": item["id"], "property": item["property"], "value": incoming(item)}
                    for item in callback["state"]
                ],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            return response.get_json()["response"]

        first = select("membership-find-button.n_clicks", search="CCC")
        self.assertEqual(first["membership-selected-symbol"]["data"], "CCC")
        self.assertEqual(first["membership-hot-grid"]["selectedRows"], {"ids": ["CCC"]})
        self.assertEqual(first["observation-overlay-symbol"]["value"], "CCC")
        self.assertEqual(first["chart-symbol-current"]["children"], "CCC")
        self.assertEqual(controller.snapshot().observation_overlay.current_band, MembershipBand.HOT)
        second = select("observation-overlay-symbol-apply.n_clicks", graph="BBB")
        self.assertEqual(second["membership-selected-symbol"]["data"], "BBB")
        self.assertEqual(second["membership-focus-grid"]["selectedRows"], {"ids": ["BBB"]})
        self.assertEqual(second["membership-search-symbol"]["value"], "BBB")
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "BBB")
        self.assertEqual(controller.snapshot().observation_overlay.current_band, MembershipBand.FOCUS)
        rejected = select("membership-find-button.n_clicks", search="notlisted")
        self.assertIsNone(rejected["membership-selected-symbol"]["data"])
        self.assertIn("NOTLISTED is not a listed member", rejected["membership-search-status"]["children"])
        self.assertEqual(
            rejected["observation-overlay-search-status"]["children"],
            rejected["membership-search-status"]["children"],
        )
        self.assertEqual(rejected["membership-search-symbol"]["value"], "NOTLISTED")
        self.assertEqual(rejected["observation-overlay-symbol"]["value"], "NOTLISTED")
        self.assertEqual(rejected["chart-symbol-current"]["children"], "BBB")
        for tier in ("uni", "focus", "hot"):
            self.assertEqual(rejected[f"membership-{tier}-grid"]["selectedRows"], [])
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "BBB")

        from_graph = select("observation-overlay-symbol-apply.n_clicks", graph="wrong")
        self.assertIsNone(from_graph["membership-selected-symbol"]["data"])
        self.assertEqual(from_graph["membership-search-symbol"]["value"], "WRONG")
        self.assertEqual(from_graph["observation-overlay-symbol"]["value"], "WRONG")
        self.assertEqual(
            from_graph["membership-search-status"]["children"],
            from_graph["observation-overlay-search-status"]["children"],
        )
        self.assertIn("WRONG is not a listed member", from_graph["membership-search-status"]["children"])
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "BBB")

        restored = select("membership-find-button.n_clicks", search="aaa")
        self.assertEqual(restored["membership-selected-symbol"]["data"], "AAA")
        self.assertEqual(restored["membership-search-symbol"]["value"], "AAA")
        self.assertEqual(restored["observation-overlay-symbol"]["value"], "AAA")
        self.assertEqual(
            restored["membership-search-status"]["children"],
            restored["observation-overlay-search-status"]["children"],
        )
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "AAA")

    def test_rejected_find_clears_stale_symbol_inspector(self) -> None:
        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()

        # A prior valid selection can have fully populated saved quote details.
        selection_key, selection = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "membership-selected-symbol" for item in value["output"])
        )
        response = client.post("/_dash-update-component", json={
            "output": selection_key,
            "outputs": [
                {"id": item.component_id, "property": item.component_property}
                for item in selection["output"]
            ],
            "changedPropIds": ["membership-find-button.n_clicks"],
            "inputs": [
                {
                    "id": item["id"], "property": item["property"],
                    "value": 1 if item["id"] == "membership-find-button" else None,
                }
                for item in selection["inputs"]
            ],
            "state": [
                {
                    "id": item["id"], "property": item["property"],
                    "value": "NOTVALID"
                    if item["id"] == "membership-search-symbol" else None,
                }
                for item in selection["state"]
            ],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["response"]
        self.assertIsNone(result["membership-selected-symbol"]["data"])
        self.assertEqual(result["membership-search-symbol"]["value"], "NOTVALID")
        self.assertEqual(result["observation-overlay-symbol"]["value"], "NOTVALID")
        self.assertEqual(
            result["membership-search-status"]["children"],
            result["observation-overlay-search-status"]["children"],
        )

        inspector_key, inspector = next(
            (key, value) for key, value in app.callback_map.items()
            if getattr(value["output"], "component_id", None) == "membership-symbol-inspector"
        )
        inspector_response = client.post("/_dash-update-component", json={
            "output": inspector_key,
            "outputs": {
                "id": "membership-symbol-inspector", "property": "children"
            },
            "changedPropIds": ["membership-selected-symbol.data"],
            "inputs": [
                {"id": "membership-selected-symbol", "property": "data", "value": None},
                {"id": "rendered-event-count", "property": "data", "value": 1},
            ],
            "state": [],
        })
        self.addCleanup(inspector_response.close)
        self.assertEqual(inspector_response.status_code, 200)
        inspector_text = json.dumps(inspector_response.get_json())
        self.assertIn("Select a current member to inspect it", inspector_text)
        self.assertNotIn("BBB", inspector_text)
        self.assertEqual(controller.snapshot().observation_overlay.symbol, "AAA")

    def test_membership_lists_follow_replay_revision_not_final_session(self) -> None:
        controller = overlay_controller()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        callback_key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "membership-focus-grid" and item.component_property == "rowData"
                    for item in value["output"])
        )

        def current_lists() -> dict[str, Any]:
            response = client.post("/_dash-update-component", json={
                "output": callback_key,
                "outputs": [
                    {"id": item.component_id, "property": item.component_property}
                    for item in callback["output"]
                ],
                "changedPropIds": ["rendered-event-count.data"],
                "inputs": [{"id": "rendered-event-count", "property": "data",
                            "value": controller.snapshot().applied_event_count}],
                "state": [],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            return response.get_json()["response"]

        before = current_lists()
        self.assertEqual(before["membership-focus-grid"]["rowData"], [])
        controller.finish()
        after = current_lists()
        self.assertEqual(
            [row["symbol"] for row in after["membership-focus-grid"]["rowData"]],
            ["SPY"],
        )
        self.assertEqual(after["membership-uni-grid"]["rowData"], [])
        self.assertEqual(after["membership-focus-count"]["children"], "1")
        controller.restart()
        self.assertEqual(current_lists()["membership-focus-grid"]["rowData"], [])

    def test_live_membership_roster_never_lags_committed_status_after_burst(self) -> None:
        """Regression: displayed r0 while the journal/status already reported r3."""
        controller = three_tier_controller(with_overlay=True)
        controller.finish()
        controller.activate_live_readonly()
        base = datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc)
        new_revisions = tuple(
            MembershipRevisionEvent(SamplingHierarchyRevision(
                session_date=SESSION_DATE,
                revision=number,
                effective_at=base + timedelta(seconds=5 * number),
                uni_symbols=("AAA", "BBB", "CCC"),
                focus_symbols=("BBB", "CCC"),
                hot_symbols=("CCC",) if number % 2 == 0 else (),
                source="offline-burst",
            ))
            for number in (1, 2, 3)
        )
        calls = [0]

        def live_refresh():
            calls[0] += 1
            if calls[0] == 1:
                controller.append_live_committed(new_revisions)
                return 3, "Synthetic journal effective r3"
            return 0, "Synthetic journal effective r3"

        app = create_quote_dashboard(
            controller,
            live_mode=True,
            live_refresh=live_refresh,
        )
        client = app.server.test_client()
        key, callback = next(
            (key, value)
            for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(
                item.component_id == "live-data-status" for item in value["output"]
            )
        )
        outputs = [
            {"id": item.component_id, "property": item.component_property}
            for item in callback["output"]
        ]
        for tick in (1, 2):
            response = client.post("/_dash-update-component", json={
                "output": key,
                "outputs": outputs,
                "changedPropIds": ["live-tail-tick.n_intervals"],
                "inputs": [
                    {
                        "id": "live-tail-tick",
                        "property": "n_intervals",
                        "value": tick,
                    }
                ],
                "state": [],
            })
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            updates = response.get_json()["response"]
            self.assertIn("r3", updates["live-data-status"]["children"])
            self.assertEqual(
                updates["live-refresh-count"]["data"],
                {"event_count": 4, "refresh": tick},
            )
            self.assertEqual(
                [item["symbol"] for item in
                 updates["membership-hot-grid"]["rowData"]],
                [],
            )
            self.assertEqual(
                [item["symbol"] for item in
                 updates["membership-focus-grid"]["rowData"]],
                ["BBB", "CCC"],
            )
            self.assertEqual(
                updates["membership-hot-count"]["children"], "0"
            )
            self.assertEqual(
                updates["membership-focus-count"]["children"], "2"
            )

        inspector_key, inspector = next(
            (key, value)
            for key, value in app.callback_map.items()
            if getattr(value["output"], "component_id", None)
            == "membership-symbol-inspector"
        )
        self.assertIn(
            ("live-refresh-count", "data"),
            [(item["id"], item["property"]) for item in inspector["inputs"]],
        )
        inspection = client.post("/_dash-update-component", json={
            "output": inspector_key,
            "outputs": {
                "id": "membership-symbol-inspector", "property": "children"
            },
            "changedPropIds": ["live-refresh-count.data"],
            "inputs": [
                {
                    "id": "membership-selected-symbol",
                    "property": "data",
                    "value": "CCC",
                },
                {
                    "id": "live-refresh-count",
                    "property": "data",
                    "value": {"event_count": 4, "refresh": 2},
                },
            ],
            "state": [],
        })
        self.addCleanup(inspection.close)
        self.assertEqual(inspection.status_code, 200)
        payload = json.dumps(inspection.get_json())
        self.assertIn("CCC", payload)
        self.assertIn("FOCUS", payload)
        self.assertIn("r3", payload)

        chart = next(
            value for value in app.callback_map.values()
            if isinstance(value["output"], list)
            and any(
                item.component_id == "observation-overlay-chart"
                and item.component_property == "figure"
                for item in value["output"]
            )
        )
        self.assertIn(
            ("live-refresh-count", "data"),
            [(item["id"], item["property"]) for item in chart["inputs"]],
        )

    def test_real_time_workspace_is_explicitly_readonly_and_refreshes_saved_status(self) -> None:
        controller = overlay_controller()
        controller.finish()
        app = create_quote_dashboard(
            controller,
            live_mode=True,
            live_refresh=lambda: (
                0,
                "Committed journal · saved controller phase COLLECTING_DEGRADED "
                "(liveness not verified)",
            ),
        )
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        self.assertEqual(layout.status_code, 200)
        raw_markup = layout.get_data(as_text=True)
        displayed_text = json.dumps(layout.get_json(), ensure_ascii=False)
        self.assertIn('"id":"live-tail-tick"', raw_markup)
        self.assertIn('"id":"live-data-status"', raw_markup)
        self.assertIn('"value":"real-time"', raw_markup)
        self.assertIn("Real Time · committed read-only", displayed_text)
        self.assertIn("REAL TIME · READ-ONLY", displayed_text)
        self.assertNotIn('"id":"operator-confirm-button"', raw_markup)
        self.assertIn('"disabled":true', raw_markup.lower())

        key, callback = next(
            (key, value) for key, value in app.callback_map.items()
            if isinstance(value["output"], list)
            and any(item.component_id == "live-data-status" for item in value["output"])
        )
        response = client.post("/_dash-update-component", json={
            "output": key,
            "outputs": [
                {"id": item.component_id, "property": item.component_property}
                for item in callback["output"]
            ],
            "changedPropIds": ["live-tail-tick.n_intervals"],
            "inputs": [
                {"id": "live-tail-tick", "property": "n_intervals", "value": 1},
            ],
            "state": [],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "liveness not verified",
            response.get_json()["response"]["live-data-status"]["children"],
        )

    def test_activity_bar_selects_sidebar_without_mutating_replay(self) -> None:
        controller = overlay_controller()
        app = create_quote_dashboard(controller)
        original = controller.snapshot().applied_event_count
        client = app.server.test_client()

        selected = client.post(
            "/_dash-update-component",
            json={
                "output": "activity-section.data",
                "outputs": {"id": "activity-section", "property": "data"},
                "inputs": [
                    {"id": f"activity-{section}", "property": "n_clicks", "value": 1 if section == "replay" else None}
                    for section in ("information", "find", "graph", "replay", "backtest", "trading")
                ],
                "changedPropIds": ["activity-replay.n_clicks"],
                "state": [{"id": "activity-section", "property": "data", "value": "graph"}],
            },
        )
        self.addCleanup(selected.close)
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.get_json()["response"]["activity-section"]["data"], "replay")

        callback_key, callback = next(
            (key, item)
            for key, item in app.callback_map.items()
            if any(value["id"] == "activity-section" for value in item["inputs"])
        )
        response = client.post(
            "/_dash-update-component",
            json={
                "output": callback_key,
                "outputs": [
                    {"id": output.component_id, "property": output.component_property}
                    for output in callback["output"]
                ],
                "changedPropIds": ["activity-section.data"],
                "inputs": [{"id": "activity-section", "property": "data", "value": "replay"}],
                "state": [],
            },
        )
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        updates = response.get_json()["response"]
        self.assertEqual(updates["overlay-sidebar"]["style"], {"display": "none"})
        self.assertEqual(updates["replay-controls-panel"]["style"], {"display": "grid"})
        self.assertIn("activity-button-selected", updates["activity-replay"]["className"])
        self.assertEqual(controller.snapshot().applied_event_count, original)

    def test_activity_panels_retract_switch_and_reopen_without_mutating_workspace(self) -> None:
        controller = overlay_controller()
        controller.finish()
        before = controller.snapshot()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        selector = app.callback_map["activity-section.data"]
        key, display = next(
            (key, value) for key, value in app.callback_map.items()
            if any(item["id"] == "activity-section" for item in value["inputs"])
        )
        sections = ("information", "find", "graph", "replay", "backtest", "trading")
        current = "graph"
        # Exercise all panels, including the separately mounted replay controls.
        for clicked, expected in (
            ("graph", "retracted"), ("find", "find"), ("find", "retracted"),
            ("information", "information"), ("graph", "graph"),
            ("replay", "replay"), ("replay", "retracted"),
            ("backtest", "backtest"), ("trading", "trading"),
            ("trading", "retracted"), ("graph", "graph"),
        ):
            with self.subTest(current=current, clicked=clicked):
                response = client.post("/_dash-update-component", json={
                    "output": "activity-section.data",
                    "outputs": {"id": "activity-section", "property": "data"},
                    "inputs": [
                        dict(item, value=1 if item["id"] == f"activity-{clicked}" else None)
                        for item in selector["inputs"]
                    ],
                    "state": [{"id": "activity-section", "property": "data", "value": current}],
                    "changedPropIds": [f"activity-{clicked}.n_clicks"],
                })
                self.addCleanup(response.close)
                self.assertEqual(response.status_code, 200)
                current = response.get_json()["response"]["activity-section"]["data"]
                self.assertEqual(current, expected)
                rendered = client.post("/_dash-update-component", json={
                    "output": key,
                    "outputs": [
                        {"id": item.component_id, "property": item.component_property}
                        for item in display["output"]
                    ],
                    "inputs": [{"id": "activity-section", "property": "data", "value": current}],
                    "state": [],
                    "changedPropIds": ["activity-section.data"],
                })
                self.addCleanup(rendered.close)
                self.assertEqual(rendered.status_code, 200)
                updates = rendered.get_json()["response"]
                self.assertEqual(updates["dashboard-page"]["data-panels-retracted"],
                                 "true" if expected == "retracted" else "false")
                self.assertEqual(updates["activity-panel-slot"]["aria-hidden"],
                                 "true" if expected == "retracted" else "false")
                if expected == "retracted":
                    self.assertNotIn("overlay-sidebar", updates)
                    self.assertNotIn("replay-controls-panel", updates)
                else:
                    self.assertEqual(updates["overlay-sidebar"]["style"]["display"],
                                     "none" if expected == "replay" else "block")
                    self.assertEqual(updates["replay-controls-panel"]["style"]["display"],
                                     "grid" if expected == "replay" else "none")
                for section in sections:
                    button = updates[f"activity-{section}"]
                    self.assertEqual(button["aria-expanded"], "true" if section == expected else "false")
                    self.assertEqual("activity-button-selected" in button["className"], section == expected)
                    if section != "replay":
                        if expected == "retracted":
                            self.assertNotIn(f"sidebar-{section}", updates)
                        else:
                            self.assertEqual(updates[f"sidebar-{section}"]["style"]["display"],
                                             "block" if section == expected else "none")
                # Only styles, button state and the layout attribute change.
                self.assertNotIn("membership-selected-symbol", updates)
                self.assertNotIn("observation-overlay-symbol", updates)
                self.assertNotIn("observation-overlay-units", updates)
                self.assertNotIn("theme-preference", updates)
        after = controller.snapshot()
        self.assertEqual(after.applied_event_count, before.applied_event_count)
        self.assertEqual(after.observation_overlay.symbol, before.observation_overlay.symbol)
        stylesheet = client.get("/assets/quote_dashboard.css")
        self.addCleanup(stylesheet.close)
        self.assertIn(b'.dashboard-shell[data-panels-retracted="true"]', stylesheet.data)
        self.assertIn(b'width 200ms ease-in-out', stylesheet.data)
        self.assertIn(b'width: 0 !important;', stylesheet.data)
        self.assertIn(b'prefers-reduced-motion', stylesheet.data)
        asset = client.get("/assets/overlay_activity_panel.js")
        self.addCleanup(asset.close)
        self.assertEqual(asset.status_code, 200)
        self.assertIn(b"slot.inert = closed", asset.data)
        self.assertIn(b"transitionend", asset.data)

    def test_information_panel_shows_and_copies_distinct_saved_provenance(self) -> None:
        controller = overlay_controller()
        app = create_quote_dashboard(
            controller, information_reader=lambda: [
                ("Overlay", [("Git commit", "viewer-commit")]),
                ("Polling run: UNI", [("Git commit (recorded)", "collector-commit")]),
            ],
        )
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        self.assertEqual(layout.status_code, 200)
        for value in (b"information-content", b"information-copy", b"viewer-commit", b"collector-commit", b"Current date (ET)", b"Loaded session date"):
            self.assertIn(value, layout.data)
        key, callback = next((key, value) for key, value in app.callback_map.items()
                             if any(item["id"] == "information-refresh-tick" for item in value["inputs"]))
        response = client.post("/_dash-update-component", json={
            "output": key,
            "outputs": [{"id": item.component_id, "property": item.component_property} for item in callback["output"]],
            "inputs": [
                {"id": "information-refresh-tick", "property": "n_intervals", "value": 1},
                {"id": "activity-section", "property": "data", "value": "information"},
                {"id": "chart-symbol-current", "property": "children", "value": "MSFT"},
            ],
            "state": [],
            "changedPropIds": ["information-refresh-tick.n_intervals"],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        copied = response.get_json()["response"]["information-copy"]["content"]
        self.assertIn("Chart symbol: MSFT", copied)
        self.assertIn("Git commit: viewer-commit", copied)
        self.assertIn("Git commit (recorded): collector-commit", copied)

    def test_information_groups_default_states_and_refresh_identity(self) -> None:
        controller = overlay_controller()
        saved_sections = [
            ("Overlay", [("Git commit", "viewer-commit")]),
            ("Polling evidence", [("Recorded polling runs", "3")]),
            ("Polling controller", [("Cadence profile", "interleaved-v1")]),
            ("Polling run: UNI", [("Run ID", "uni-0")]),
            ("Polling run: FOCUS", [("Run ID", "focus-0")]),
            ("Polling run: HOT", [("Run ID", "hot-0")]),
        ]
        app = create_quote_dashboard(controller, information_reader=lambda: saved_sections)
        client = app.server.test_client()
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        self.assertEqual(layout.status_code, 200)

        def details(node):
            if isinstance(node, list):
                for value in node:
                    yield from details(value)
            elif isinstance(node, dict):
                props = node.get("props", {})
                if node.get("type") == "Details" and "data-information-key" in props:
                    yield props
                for value in node.values():
                    yield from details(value)

        groups = list(details(layout.get_json()))
        self.assertEqual([group["children"][0]["props"]["children"] for group in groups],
                         ["Session", "Overlay", "Polling evidence", "Polling controller",
                          "Polling run: UNI", "Polling run: FOCUS", "Polling run: HOT"])
        self.assertEqual([group["open"] for group in groups], [True, True, True, False, False, False, False])
        self.assertIn("chart-symbol-current", json.dumps(groups[0]))
        self.assertEqual(layout.data.count(b'"id":"chart-symbol-current"'), 1)
        keys = [group["data-information-key"] for group in groups]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(keys[-3:], ["run:uni-0", "run:focus-0", "run:hot-0"])

        # A live refresh may add a restarted worker. Its key is distinct and
        # the prior runs retain their identities; the stable Session wrapper
        # is not replaced by the refresh callback.
        saved_sections.insert(4, ("Polling run: UNI", [("Run ID", "uni-1")]))
        callback_key, callback = next((key, value) for key, value in app.callback_map.items()
                                      if any(item["id"] == "information-refresh-tick" for item in value["inputs"]))
        response = client.post("/_dash-update-component", json={
            "output": callback_key,
            "outputs": [{"id": item.component_id, "property": item.component_property} for item in callback["output"]],
            "inputs": [
                {"id": "information-refresh-tick", "property": "n_intervals", "value": 1},
                {"id": "activity-section", "property": "data", "value": "information"},
                {"id": "chart-symbol-current", "property": "children", "value": "MSFT"},
            ],
            "state": [],
            "changedPropIds": ["information-refresh-tick.n_intervals"],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["response"]
        refreshed = list(details(result["information-content"]["children"]))
        refreshed_keys = [group["data-information-key"] for group in refreshed]
        self.assertEqual(refreshed_keys, [*keys[1:4], "run:uni-0", "run:uni-1", "run:focus-0", "run:hot-0"])
        self.assertNotIn("chart-symbol-current", json.dumps(result["information-session-content"]))
        self.assertFalse(next(group["open"] for group in refreshed if group["data-information-key"] == "run:uni-1"))
        copied = result["information-copy"]["content"]
        for value in ("Chart symbol: MSFT", "Run ID: uni-0", "Run ID: uni-1",
                      "Run ID: focus-0", "Run ID: hot-0", "Cadence profile: interleaved-v1"):
            self.assertIn(value, copied)
        script = client.get("/assets/overlay_information_sections.js")
        self.addCleanup(script.close)
        self.assertEqual(script.status_code, 200)
        self.assertIn(b"choices.get(key)", script.data)
        self.assertIn(b"new MutationObserver(reconcile)", script.data)

    def test_live_activity_opens_time_controls_with_replay_disabled(self) -> None:
        controller = overlay_controller()
        controller.finish()
        controller.activate_live_readonly()
        app = create_quote_dashboard(
            controller, live_mode=True, live_refresh=lambda: (0, "Synthetic committed source"),
        )
        client = app.server.test_client()
        selector = app.callback_map["activity-section.data"]
        response = client.post("/_dash-update-component", json={
            "output": "activity-section.data",
            "outputs": {"id": "activity-section", "property": "data"},
            "inputs": [
                dict(item, value=1 if item["id"] == "activity-replay" else None)
                for item in selector["inputs"]
            ],
            "state": [{"id": "activity-section", "property": "data", "value": "find"}],
            "changedPropIds": ["activity-replay.n_clicks"],
        })
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["response"]["activity-section"]["data"], "replay")
        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)
        def find(node, component_id):
            if isinstance(node, dict):
                if node.get("props", {}).get("id") == component_id:
                    return node["props"]
                for value in node.values():
                    found = find(value, component_id)
                    if found is not None:
                        return found
            elif isinstance(node, list):
                for value in node:
                    found = find(value, component_id)
                    if found is not None:
                        return found
            return None
        tree=layout.get_json()
        self.assertFalse(find(tree,"activity-replay").get("disabled",False))
        panel=find(tree,"replay-controls-panel")
        self.assertIn("replay-controls-live", panel["className"].split())
        self.assertEqual(find(panel,"replay-status")["children"],"Following journal")
        self.assertEqual(find(panel,"workspace-mode")["value"],"real-time")
        self.assertIsNone(find(find(tree,"main-workspace"),"workspace-mode"))
        for component_id in (
            "historical-date-picker","historical-date-prev","historical-date-next",
            "replay-toggle","replay-step","replay-restart","replay-seek-time",
            "replay-seek","replay-speed",
        ):
            self.assertTrue(find(panel,component_id)["disabled"], component_id)
        self.assertTrue(find(tree,"replay-tick")["disabled"])

    def test_live_replay_callback_cannot_reenable_controls_or_mutate_state(self):
        controller=overlay_controller()
        controller.finish()
        controller.activate_live_readonly()
        before=controller.snapshot()
        app=create_quote_dashboard(controller,live_mode=True,live_refresh=lambda:(0,"committed"))
        client=app.server.test_client()
        key,cb=next((key,cb) for key,cb in app.callback_map.items()
                    if any(i["id"]=="replay-toggle" for i in cb["inputs"]))
        outputs=[{"id":o.component_id,"property":o.component_property} for o in cb["output"]]
        for trigger in ("replay-toggle","replay-restart","replay-seek","replay-step","replay-speed"):
            with self.subTest(trigger=trigger):
                prop="value" if trigger=="replay-speed" else "n_clicks"
                values={"replay-speed":390,"live-refresh-count":{"event_count":before.applied_event_count,"refresh":1}}
                response=client.post("/_dash-update-component",json={
                    "output":key,"outputs":outputs,
                    "inputs":[dict(i,value=values.get(i["id"],1)) for i in cb["inputs"]],
                    "state":[dict(i,value=before.applied_event_count if i["id"]=="rendered-event-count" else "10:00:00") for i in cb["state"]],
                    "changedPropIds":[f"{trigger}.{prop}"],
                })
                self.addCleanup(response.close)
                self.assertEqual(response.status_code,200,response.data[:500])
                result=response.get_json()["response"]
                for item in ("replay-toggle","replay-step","replay-tick"):
                    self.assertTrue(result[item]["disabled"])
                self.assertEqual(result["replay-status"]["children"],"Following journal")
                self.assertEqual(controller.snapshot(),before)

    def test_operational_health_refreshes_while_replay_is_paused_without_advancing_it(self):
        controller = two_event_controller()
        status = {"state": "CURRENT", "reason": "Recent monitor check", "observed_at_utc": "2026-10-08T17:30:00+00:00",
                  "channels": {"focus": {"state": "RUNNING", "reason": "committed", "missing_slot_count": 17}}}
        app = create_quote_dashboard(controller, acquisition_health_reader=lambda: status)
        before = controller.snapshot().applied_event_count
        status["state"] = "STALE"
        client = app.server.test_client()
        response = client.post("/_dash-update-component", json={
            "output": "acquisition-health-panel.children",
            "outputs": {"id": "acquisition-health-panel", "property": "children"},
            "changedPropIds": ["acquisition-health-tick.n_intervals"],
            "inputs": [{"id": "acquisition-health-tick", "property": "n_intervals", "value": 1}], "state": [],
        })
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        self.assertIn("STALE", text)
        self.assertIn("Last reported: RUNNING", text)
        self.assertIn("17", text)
        self.assertEqual(controller.snapshot().applied_event_count, before)

    def test_missing_external_health_is_a_compact_notice_not_a_replay_failure(self) -> None:
        controller = three_tier_controller()
        controller.finish()
        app = create_quote_dashboard(controller, acquisition_health_reader=lambda: {
            "state": "UNAVAILABLE",
            "reason": "[WinError 3] The system cannot find the path specified: C:\\QA\\polling_health\\latest.json",
            "channels": {},
        })
        client = app.server.test_client()
        response = client.get("/_dash-layout")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        markup = json.dumps(response.get_json(), ensure_ascii=False)
        self.assertIn("Acquisition health · not attached", markup)
        self.assertIn("--polling-health-directory", markup)
        self.assertNotIn("WinError", markup)
        self.assertNotIn("Replay monitor", markup)

    def test_clicked_candle_field_sets_visible_reference(self) -> None:
        controller = overlay_controller()
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()
        callback_key, callback = next(
            (key, value)
            for key, value in app.callback_map.items()
            if any(
                item["id"] == "observation-overlay-chart"
                and item["property"] == "clickData"
                for item in value["inputs"]
            )
        )
        from mb_market_data.observation_overlay_view import (
            build_observation_overlay_figure,
        )

        figure = json.loads(
            build_observation_overlay_figure(
                controller.snapshot().observation_overlay
            ).to_json()
        )
        values = {
            ("observation-overlay-set-reference", "n_clicks"): 1,
            ("observation-overlay-reset-reference", "n_clicks"): None,
            ("observation-overlay-chart", "clickData"): {
                "points": [{"curveNumber": 0, "pointNumber": 0}]
            },
            ("membership-selected-symbol", "data"): "SPY",
            ("observation-overlay-reference-mode", "data"): True,
            ("observation-overlay-chart", "figure"): figure,
            ("observation-overlay-candle-field", "value"): "high",
        }
        response = client.post(
            "/_dash-update-component",
            json={
                "output": callback_key,
                "outputs": [
                    {"id": item.component_id, "property": item.component_property}
                    for item in callback["output"]
                ],
                "changedPropIds": ["observation-overlay-chart.clickData"],
                "inputs": [
                    dict(
                        id=item["id"],
                        property=item["property"],
                        value=values[(item["id"], item["property"])],
                    )
                    for item in callback["inputs"]
                ],
                "state": [
                    dict(
                        id=item["id"],
                        property=item["property"],
                        value=values[(item["id"], item["property"])],
                    )
                    for item in callback["state"]
                ],
            },
        )
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        selected = response.get_json()["response"]["observation-overlay-reference"][
            "data"
        ]
        self.assertEqual(selected["price"], 102.0)
        self.assertIn("candle high", selected["label"])

    def test_optional_observation_overlay_is_in_layout_and_callbacks(self) -> None:
        controller = overlay_controller()
        controller.finish()
        app = create_quote_dashboard(controller)
        client = app.server.test_client()

        layout = client.get("/_dash-layout")
        self.addCleanup(layout.close)

        self.assertEqual(layout.status_code, 200)
        self.assertIn(b"observation-overlay-panel", layout.data)
        self.assertIn(b"observation-overlay-chart", layout.data)
        self.assertIn(b"Observation Overlay", layout.data)
        self.assertIn(b"Focus", layout.data)
        self.assertIn(b"dashboard-tabs", layout.data)
        self.assertIn(b'"value":"monitor"', layout.data)
        self.assertIn(b"Time Controls", layout.data)
        self.assertNotIn(b"Replay Settings", layout.data)
        for channel in ("uni", "focus", "hot"):
            self.assertIn(
                f"observation-overlay-{channel}-size".encode(),
                layout.data,
            )
            self.assertIn(
                f"observation-overlay-{channel}-opacity".encode(),
                layout.data,
            )
        self.assertNotIn(b"observation-overlay-height", layout.data)
        self.assertIn(b'"label":"Standard","value":"standard"', layout.data)
        self.assertNotIn(b'"label":"Small","value":"small"', layout.data)
        self.assertNotIn(b"observation-overlay-off-hours", layout.data)
        self.assertIn(b"observation-overlay-detailed-hover", layout.data)
        self.assertIn(b"observation-overlay-shift-hover", layout.data)
        asset = client.get("/assets/observation_overlay_hover.js")
        self.addCleanup(asset.close)
        self.assertEqual(asset.status_code, 200)
        self.assertIn(b"observation-overlay-shift-hover", asset.data)
        self.assertIn(b"observation-overlay-viewport", layout.data)
        self.assertIn(b"observation-overlay-units", layout.data)
        self.assertIn(b"observation-overlay-set-reference", layout.data)
        self.assertNotIn(b"observation-overlay-uni-visible", layout.data)
        for tab in ("Membership", "Charts", "Indicators", "Monitor", "Alerts"):
            self.assertIn(f'"label":"{tab}"'.encode(), layout.data)
        for activity in ("information", "find", "graph", "replay", "backtest", "trading"):
            self.assertIn(f'"id":"activity-{activity}"'.encode(), layout.data)

        def find_component(node: Any, component_id: str) -> Any:
            if isinstance(node, dict):
                if node.get("props", {}).get("id") == component_id:
                    return node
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

        tree = layout.get_json()
        sidebar = find_component(tree, "overlay-sidebar")
        chart_panel = find_component(tree, "observation-overlay-panel")
        main_workspace = find_component(tree, "main-workspace")
        mode_selector = find_component(tree, "workspace-mode")
        self.assertIsNotNone(sidebar)
        self.assertIsNotNone(chart_panel)
        self.assertIsNotNone(main_workspace)
        self.assertIsNotNone(mode_selector)
        self.assertEqual(mode_selector["props"]["value"], "historical")
        self.assertEqual(
            mode_selector["props"]["options"],
            [
                {"label": "Real Time", "value": "real-time", "disabled": True},
                {"label": "Historical", "value": "historical"},
                {"label": "Backtest", "value": "backtest", "disabled": True},
            ],
        )
        workspace_children = main_workspace["props"]["children"]
        self.assertEqual(len(workspace_children), 2)
        self.assertIsNone(find_component(main_workspace, "workspace-mode"))
        self.assertIsNotNone(find_component(find_component(tree, "replay-controls-panel"), "workspace-mode"))
        self.assertNotIn("replay-controls-live", find_component(tree, "replay-controls-panel")["props"]["className"].split())
        self.assertEqual(workspace_children[1]["props"]["id"], "dashboard-tabs")
        self.assertIn("observation-overlay-units", json.dumps(sidebar))
        self.assertNotIn("observation-overlay-units", json.dumps(chart_panel))
        self.assertEqual(layout.data.count(b'"id":"observation-overlay-units"'), 1)
        overlay_callbacks = [
            (key, callback)
            for key, callback in app.callback_map.items()
            if any(item["id"] == "replay-clock" for item in callback["inputs"])
            and isinstance(callback["output"], list)
            and any(item.component_id == "observation-overlay-chart" for item in callback["output"])
        ]
        self.assertEqual(len(overlay_callbacks), 1)
        callback_key, callback = overlay_callbacks[0]
        outputs = [
            {
                "id": item.component_id,
                "property": item.component_property,
            }
            for item in callback["output"]
        ]
        response = client.post(
            "/_dash-update-component",
            json={
                "output": callback_key,
                "outputs": outputs,
                "changedPropIds": ["observation-overlay-chart.relayoutData"],
                "inputs": [
                    {
                        "id": item["id"],
                        "property": item["property"],
                        "value": {
                            ("replay-clock", "children"): "2026-09-11 09:30:00.000 ET",
                            ("theme-preference", "modified_timestamp"): 0,
                            ("observation-overlay-uni-size", "value"): "standard",
                            ("observation-overlay-uni-opacity", "value"): 25,
                            (
                                "observation-overlay-focus-size",
                                "value",
                            ): "standard",
                            (
                                "observation-overlay-focus-opacity",
                                "value",
                            ): 55,
                            ("observation-overlay-hot-size", "value"): "big",
                            ("observation-overlay-hot-opacity", "value"): 100,
                            ("observation-overlay-detailed-hover", "value"): ["show"],
                            ("observation-overlay-shift-hover", "data"): True,
                            ("observation-overlay-units", "value"): "percent",
                            ("observation-overlay-reference", "data"): None,
                            ("observation-overlay-chart", "relayoutData"): {
                                "xaxis3.range": [
                                    "2026-09-11 09:25:00",
                                    "2026-09-11 09:35:00",
                                ]
                            },
                            ("membership-selected-symbol", "data"): "SPY",
                        }[(item["id"], item["property"])],
                    }
                    for item in callback["inputs"]
                ],
                "state": [
                    {
                        "id": "theme-preference",
                        "property": "data",
                        "value": "dark",
                    },
                    {
                        "id": "observation-overlay-viewport",
                        "property": "data",
                        "value": None,
                    },
                ],
            },
        )
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        body = response.get_json()["response"]
        self.assertEqual(
            body["observation-overlay-band"]["children"],
            "Focus",
        )
        traces = body["observation-overlay-chart"]["figure"]["data"]
        self.assertEqual(
            tuple(trace["name"] for trace in traces),
            ("Nasdaq halts", "Navigator host"),
        )
        self.assertFalse(traces[0]["showlegend"])
        self.assertEqual(traces[0]["x"], [None])
        self.assertEqual(traces[0]["y"], [None])
        self.assertEqual(traces[-1]["xaxis"], "x3")
        self.assertEqual(traces[-1]["yaxis"], "y3")
        self.assertFalse(traces[-1]["showlegend"])
        self.assertEqual(traces[-1]["hoverinfo"], "skip")
        layout = body["observation-overlay-chart"]["figure"]["layout"]
        self.assertEqual(
            tuple(
                datetime.fromisoformat(value).strftime("%H:%M")
                for value in layout["xaxis3"]["range"]
            ),
            ("09:30", "09:40"),
        )
        self.assertEqual(
            body["observation-overlay-viewport"]["data"]["mode"], "follow"
        )
        self.assertEqual(layout["height"], 800)
        self.assertEqual(layout["hovermode"], "closest")
        self.assertEqual(layout["yaxis"]["title"]["text"], "Price (0% reference unavailable)")
        self.assertIn(
            "Percent unavailable; showing Price", body["observation-overlay-reference-label"]["children"]
        )
        self.assertEqual(
            body["observation-overlay-chart"]["className"],
            "overlay-chart",
        )

    def test_normalizes_overlay_display_controls(self) -> None:
        self.assertEqual(
            _overlay_point_style("standard", 10).opacity,
            0.1,
        )
        bounded = _overlay_point_style("invalid", 500)
        self.assertEqual(bounded.size, "standard")
        self.assertEqual(bounded.opacity, 1.0)

    def test_explains_membership_and_quote_provenance_columns(self) -> None:
        columns = {column["field"]: column for column in _column_definitions()}

        for field in (
            "uni_revision",
            "focus_revision",
            "hot_revision",
            "latest_channel",
            "mark",
        ):
            self.assertTrue(columns[field]["headerTooltip"])

    def test_serves_layout_and_packaged_assets(self) -> None:
        controller = QuoteDashboardReplayController(
            timeline=ReplayTimeline(date(2026, 9, 11), 0, None, None),
            event_factory=lambda: iter(()),
        )
        stop_event = Event()
        app = create_quote_dashboard(
            controller,
            request_server_stop=stop_event.set,
        )
        client = app.server.test_client()

        page = client.get("/")
        layout = client.get("/_dash-layout")
        stylesheet = client.get("/assets/quote_dashboard.css")
        favicon = client.get("/assets/favicon.svg")
        shutdown_script = client.get("/assets/overlay_stop_confirmation.js")
        for response in (page, layout, stylesheet, favicon, shutdown_script):
            self.addCleanup(response.close)

        self.assertEqual(page.status_code, 200)
        self.assertEqual(layout.status_code, 200)
        self.assertIn(b"market-state-grid", layout.data)
        self.assertIn(b"replay-toggle", layout.data)
        self.assertIn(b"replay-seek-time", layout.data)
        self.assertIn(b"replay-seek", layout.data)
        self.assertIn(b"theme-toggle", layout.data)
        self.assertIn(b"theme-preference", layout.data)
        self.assertIn(b"replay-speed-dropdown", layout.data)
        self.assertIn(b"server-stop", layout.data)
        self.assertNotIn(b"observation-overlay-panel", layout.data)
        self.assertEqual(len(app.callback_map), 12)
        self.assertTrue(any(
            any(item["id"] == "information-refresh-tick" for item in callback["inputs"])
            for callback in app.callback_map.values()
        ))
        self.assertEqual(stylesheet.status_code, 200)
        self.assertEqual(shutdown_script.status_code, 200)
        self.assertIn(b"Overlay viewer stopped", shutdown_script.data)
        self.assertIn(b"daily Uni / Focus / Hot", shutdown_script.data)
        self.assertIn(b"@media print", stylesheet.data)
        self.assertIn(b".dash-dropdown-content", stylesheet.data)
        self.assertIn(b".replay-speed-dropdown .Select-control", stylesheet.data)
        self.assertIn(b".replay-speed-dropdown .Select-menu-outer", stylesheet.data)
        self.assertIn(b".replay-controls-live .seek-control > span", stylesheet.data)
        self.assertIn(b".dashboard-shell.theme-light .topbar", stylesheet.data)
        self.assertIn(b".dashboard-shell .replay-seek-input", stylesheet.data)
        self.assertIn(b".replay-controls-live .speed-control > span", stylesheet.data)
        self.assertIn(b".replay-controls-live .replay-speed-dropdown .Select-value-label", stylesheet.data)
        self.assertIn(b".Select-menu-outer .VirtualizedSelectFocusedOption", stylesheet.data)
        self.assertIn(b".Select-menu-outer .VirtualizedSelectSelectedOption", stylesheet.data)
        self.assertIn(b"--overlay-navigator-selected", stylesheet.data)
        self.assertIn(b"--overlay-navigator-unselected", stylesheet.data)
        self.assertIn(b"--overlay-navigator-selected: #131f2e", stylesheet.data)
        self.assertIn(b"--overlay-navigator-unselected: #0b131c", stylesheet.data)
        self.assertIn(b".rangeslider-bg", stylesheet.data)
        self.assertIn(b".rangeslider-mask-min", stylesheet.data)
        self.assertIn(b".rangeslider-mask-max", stylesheet.data)
        self.assertIn(b"fill-opacity: 0.55 !important", stylesheet.data)
        self.assertIn(b".hoverlayer .hovertext rect", stylesheet.data)
        self.assertIn(b"--overlay-hover-bg: rgba(20, 30, 40, 0.38)", stylesheet.data)
        self.assertIn(b"fill: var(--overlay-hover-bg) !important", stylesheet.data)
        self.assertIn(b"stroke-width: 1px !important", stylesheet.data)
        self.assertIn(b".overlay-display-controls", stylesheet.data)
        normalized_stylesheet = stylesheet.data.replace(b"\r\n", b"\n")
        self.assertIn(
            b".overlay-chart {\n  height: 800px;",
            normalized_stylesheet,
        )
        self.assertEqual(favicon.status_code, 200)

    def test_parses_seek_time_as_end_of_displayed_et_second(self) -> None:
        self.assertEqual(
            _parse_seek_time_utc(SESSION_DATE, " 09:30:00 "),
            datetime(
                2026,
                9,
                11,
                13,
                30,
                0,
                999_999,
                tzinfo=timezone.utc,
            ),
        )
        self.assertEqual(
            _parse_seek_time_utc(SESSION_DATE, "00:00:00"),
            datetime(
                2026,
                9,
                11,
                4,
                0,
                0,
                999_999,
                tzinfo=timezone.utc,
            ),
        )
        self.assertEqual(
            _parse_seek_time_utc(SESSION_DATE, "23:59:59"),
            datetime(
                2026,
                9,
                12,
                3,
                59,
                59,
                999_999,
                tzinfo=timezone.utc,
            ),
        )
        self.assertEqual(
            _parse_seek_time_utc(date(2026, 1, 15), "09:30:00"),
            datetime(
                2026,
                1,
                15,
                14,
                30,
                0,
                999_999,
                tzinfo=timezone.utc,
            ),
        )

    def test_rejects_invalid_seek_time_text(self) -> None:
        for value in (
            None,
            "",
            "9:30:00",
            "09:30",
            "09:30:00.5",
            "24:00:00",
            "09:60:00",
            "09:30:60",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _parse_seek_time_utc(SESSION_DATE, value)

    def test_confirmed_server_stop_requests_shutdown(self) -> None:
        stop_event = Event()
        app = create_quote_dashboard(
            single_event_controller(),
            request_server_stop=stop_event.set,
        )
        client = app.server.test_client()

        confirm_response = client.post(
            "/_dash-update-component",
            json={
                "output": "server-stop-confirm.displayed",
                "outputs": {
                    "id": "server-stop-confirm",
                    "property": "displayed",
                },
                "changedPropIds": ["server-stop.n_clicks"],
                "inputs": [
                    {
                        "id": "server-stop",
                        "property": "n_clicks",
                        "value": 1,
                    }
                ],
                "state": [],
            },
        )
        self.addCleanup(confirm_response.close)
        self.assertEqual(confirm_response.status_code, 200)
        confirm_body = confirm_response.get_json()["response"]
        self.assertTrue(confirm_body["server-stop-confirm"]["displayed"])

        stop_response = client.post(
            "/_dash-update-component",
            json={
                "output": "server-stop-status.children",
                "outputs": {
                    "id": "server-stop-status",
                    "property": "children",
                },
                "changedPropIds": ["server-stop-confirm.submit_n_clicks"],
                "inputs": [
                    {
                        "id": "server-stop-confirm",
                        "property": "submit_n_clicks",
                        "value": 1,
                    }
                ],
                "state": [],
            },
        )
        self.addCleanup(stop_response.close)
        self.assertEqual(stop_response.status_code, 200)
        stop_body = stop_response.get_json()["response"]
        self.assertEqual(
            stop_body["server-stop-status"]["children"],
            "Stopping…",
        )
        self.assertTrue(stop_event.wait(1.0))

    def test_theme_callbacks_toggle_and_apply_saved_preference(self) -> None:
        app = create_quote_dashboard(single_event_controller())
        client = app.server.test_client()
        remember_key, remember = next(
            (key, value)
            for key, value in app.callback_map.items()
            if any(item["id"] == "theme-toggle" for item in value["inputs"])
        )
        remember_response = client.post(
            "/_dash-update-component",
            json={
                "output": remember_key,
                "outputs": {
                    "id": "theme-preference",
                    "property": "data",
                },
                "changedPropIds": ["theme-toggle.n_clicks"],
                "inputs": [
                    {
                        "id": "theme-toggle",
                        "property": "n_clicks",
                        "value": 1,
                    }
                ],
                "state": [
                    {
                        "id": "theme-preference",
                        "property": "data",
                        "value": "dark",
                    }
                ],
            },
        )
        self.addCleanup(remember_response.close)

        self.assertEqual(remember_response.status_code, 200)
        self.assertEqual(
            remember_response.get_json()["response"]["theme-preference"]["data"],
            "light",
        )

        apply_key, apply_callback = next(
            (key, value)
            for key, value in app.callback_map.items()
            if any(
                item["id"] == "theme-preference"
                and item["property"] == "modified_timestamp"
                for item in value["inputs"]
            )
        )
        apply_outputs = [
            {
                "id": item.component_id,
                "property": item.component_property,
            }
            for item in apply_callback["output"]
        ]
        apply_response = client.post(
            "/_dash-update-component",
            json={
                "output": apply_key,
                "outputs": apply_outputs,
                "changedPropIds": ["theme-preference.modified_timestamp"],
                "inputs": [
                    {
                        "id": "theme-preference",
                        "property": "modified_timestamp",
                        "value": 1,
                    }
                ],
                "state": [
                    {
                        "id": "theme-preference",
                        "property": "data",
                        "value": "light",
                    }
                ],
            },
        )
        self.addCleanup(apply_response.close)

        self.assertEqual(apply_response.status_code, 200)
        body = apply_response.get_json()["response"]
        self.assertEqual(
            body["dashboard-page"]["className"],
            "dashboard-shell theme-light",
        )
        self.assertEqual(body["theme-toggle"]["children"], "Dark mode")

    def test_play_callback_projects_and_returns_updated_state(self) -> None:
        controller = single_event_controller()
        app = create_quote_dashboard(controller)
        controller.set_speed(390)
        callback_key, payload = replay_callback_payload(
            app,
            changed_prop_id="replay-toggle.n_clicks",
            rendered_event_count=0,
        )

        response = app.server.test_client().post(
            "/_dash-update-component",
            json=payload,
        )
        self.addCleanup(response.close)

        self.assertEqual(response.status_code, 200)
        body = response.get_json()["response"]
        self.assertEqual(
            body["replay-status"]["children"],
            "End of recorded data",
        )
        self.assertEqual(body["metric-events"]["children"], "1")
        self.assertEqual(controller.snapshot().speed, 60)
        self.assertEqual(
            body["market-state-grid"]["rowData"][0]["symbol"],
            "SPY",
        )

    def test_seek_callback_projects_through_requested_second(self) -> None:
        controller = two_event_controller()
        app = create_quote_dashboard(controller)
        callback_key, payload = replay_callback_payload(
            app,
            changed_prop_id="replay-seek.n_clicks",
            rendered_event_count=0,
            seek_time="09:30:05",
        )

        response = app.server.test_client().post(
            "/_dash-update-component",
            json=payload,
        )
        self.addCleanup(response.close)

        self.assertEqual(response.status_code, 200)
        body = response.get_json()["response"]
        self.assertEqual(body["replay-status"]["children"], "Paused")
        self.assertEqual(
            body["replay-clock"]["children"],
            "2026-09-11 09:30:05.999 ET",
        )
        self.assertEqual(body["metric-events"]["children"], "1")
        self.assertEqual(
            body["market-state-grid"]["rowData"][0]["symbol"],
            "SPY",
        )
        snapshot = controller.snapshot()
        self.assertEqual(snapshot.applied_event_count, 1)
        self.assertEqual(
            snapshot.state.current_time_utc,
            datetime(2026, 9, 11, 13, 30, tzinfo=timezone.utc),
        )

    def test_invalid_seek_callback_preserves_replay_state(self) -> None:
        controller = two_event_controller()
        app = create_quote_dashboard(controller)
        baseline = controller.snapshot()
        callback_key, payload = replay_callback_payload(
            app,
            changed_prop_id="replay-seek.n_clicks",
            rendered_event_count=0,
            seek_time="9:30",
        )

        response = app.server.test_client().post(
            "/_dash-update-component",
            json=payload,
        )
        self.addCleanup(response.close)

        self.assertEqual(response.status_code, 200)
        body = response.get_json()["response"]
        self.assertEqual(
            body["replay-status"]["children"],
            "Seek time must use HH:MM:SS ET.",
        )
        self.assertEqual(
            body["replay-status"]["className"],
            "replay-status status-error",
        )
        self.assertEqual(controller.snapshot(), baseline)


if __name__ == "__main__":
    unittest.main()
