"""Interactive Dash application for a projected quote-event replay."""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time as perf_timer
from dataclasses import replace
from datetime import date, datetime, time, timezone
from pathlib import Path
from threading import Timer
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from mb_market_data.membership_browser import (
    TIERS,
    membership_tier_records,
    selected_symbol_details,
)
from mb_market_data.observation_overlay import ObservationOverlayData
from mb_market_data.overlay_information import NOT_RECORDED, Sections, copy_information
from mb_market_data.indicator_view import volume_indicator_children
from mb_market_data.quote_volume_indicators import DEFAULT_ROLLING_SECONDS, ROLLING_SECONDS_OPTIONS
from mb_market_data.overlay_indicators import build_volume_indicator_snapshot
from mb_market_data.history_stats import PreparedBaseline
from mb_market_data.observation_overlay_view import (
    CHANNEL_COLORS,
    OverlayPointStyle,
    build_observation_overlay_figure,
    build_observation_overlay_view,
    resolve_overlay_time_viewport,
    resolve_reference,
    selected_reference_from_click,
)
from mb_market_data.quote_dashboard_replay import (
    DashboardReplaySnapshot,
    DashboardReplayStatus,
    QuoteDashboardReplayController,
)
from mb_market_data.quote_dashboard_view import (
    QuoteDashboardView,
    build_quote_dashboard_view,
)

ASSETS_DIRECTORY = Path(__file__).with_name("assets")
ET = ZoneInfo("America/New_York")
OVERLAY_CHANNELS = ("uni", "focus", "hot")
ACTIVITY_SECTIONS = ("information", "find", "graph", "replay", "backtest", "trading")
SIDEBAR_SECTIONS = tuple(section for section in ACTIVITY_SECTIONS if section != "replay")
ACTIVITY_RETRACTED = "retracted"


def _activity_button(
    html: Any, section: str, glyph: str, title: str, *,
    active: bool, disabled: bool = False, asset_url: str | None = None,
) -> Any:
    return html.Button(
        [
            (
                html.Img(src=asset_url, alt="", className="activity-find-icon", **{"aria-hidden": "true"})
                if asset_url is not None else
                html.Span(glyph, className="activity-glyph", **{"aria-hidden": "true"})
            ),
            html.Span(title, className="activity-accessible-label"),
        ],
        id=f"activity-{section}",
        className="activity-button" + (" activity-button-selected" if active else ""),
        title=title,
        type="button",
        **({"disabled": True} if disabled else {}),
        **{
            "aria-label": title,
            "aria-controls": "replay-controls-panel" if section == "replay" else f"sidebar-{section}",
            "aria-expanded": "true" if active else "false",
        },
    )


def _overlay_point_style(
    size: str | None,
    opacity_percent: float | None,
) -> OverlayPointStyle:
    """Translate browser controls into a bounded display-only style."""

    opacity = (
        float(opacity_percent) / 100.0
        if isinstance(opacity_percent, (int, float))
        and not isinstance(opacity_percent, bool)
        else 1.0
    )
    return OverlayPointStyle(
        size=size if size in {"standard", "big"} else "standard",
        opacity=min(1.0, max(0.1, opacity)),
    )


def _overlay_channel_control(html: Any, dcc: Any, channel: str) -> Any:
    label = channel.title()
    return html.Fieldset(
        [
            html.Legend(
                label,
                style={"color": CHANNEL_COLORS[channel]},
            ),
            html.Label(
                [
                    html.Span("Point size"),
                    dcc.RadioItems(
                        id=f"observation-overlay-{channel}-size",
                        options=[
                            {"label": "Standard", "value": "standard"},
                            {"label": "Big", "value": "big"},
                        ],
                        value="standard",
                        inline=True,
                        className="overlay-size-control",
                    ),
                ]
            ),
            html.Label(
                [
                    html.Span("Opacity"),
                    dcc.Slider(
                        id=f"observation-overlay-{channel}-opacity",
                        min=10,
                        max=100,
                        step=1,
                        value=100,
                        marks={10: "10%", 50: "50%", 100: "100%"},
                        tooltip={
                            "placement": "bottom",
                            "always_visible": False,
                        },
                    ),
                ],
                className="overlay-opacity-control",
            ),
        ],
        className=f"overlay-channel-control overlay-channel-{channel}",
    )


def _find_symbol_rows(records):
    """Alphabetical ticker-only rows from the existing exclusive tier browser."""
    return [{"symbol": s} for s in sorted({
        row["symbol"] for row in (records or [])
        if isinstance(row, dict) and isinstance(row.get("symbol"), str)
    })]


def _find_controls(html: Any, dcc: Any, dag: Any, selected_symbol: str | None,
                   records: Mapping[str, list[dict[str, Any]]]) -> Any:
    """One mounted side-panel lookup sharing Membership's existing selection callback.

    Keep the original internal component IDs so existing chart selection,
    operator follow, and synchronization tests still exercise the same path.
    """
    _, tier = _membership_search_tier(records, selected_symbol)
    tier = tier or "uni"
    rows = _find_symbol_rows(records[tier])
    return html.Div(
        [
            html.Label("Find symbol", htmlFor="observation-overlay-symbol"),
            html.Div(
                [
                    dcc.Input(
                        id="observation-overlay-symbol",
                        type="text",
                        value=selected_symbol or "",
                        placeholder="Ticker",
                        maxLength=20,
                        autoComplete="off",
                        n_submit=0,
                        className="membership-search-input",
                    ),
                    html.Button(
                        "Find",
                        id="observation-overlay-symbol-apply",
                        n_clicks=0,
                        className="membership-find-button",
                    ),
                ],
                className="membership-search-row",
            ),
            html.Small("Choose a listed member. Membership, Charts and Indicators share selection."),
            html.Div(
                "Select a listed member or enter a ticker in either search field.",
                id="observation-overlay-search-status",
                role="status",
                className="membership-search-status",
            ),
            html.Div([
                html.Label("Membership tier", htmlFor="find-membership-tier"),
                dcc.Dropdown(
                    id="find-membership-tier",
                    options=[{"label": label, "value": key} for key,label in
                             (("uni","Uni only"),("focus","Focus only"),("hot","Hot"))],
                    value=tier, clearable=False, searchable=False,
                    className="replay-speed-dropdown find-tier-dropdown",
                ),
                html.Div(f"{len(rows):,} symbols",id="find-membership-count",
                         className="membership-search-status"),
                dag.AgGrid(
                    id="find-membership-grid",
                    className="ag-theme-quartz-dark market-grid find-symbol-grid",
                    rowData=rows,
                    columnDefs=[{"field":"symbol","headerName":"Symbol","flex":1,
                                 "minWidth":85,"cellClass":"symbol-cell"}],
                    defaultColDef={"sortable":True,"resizable":False,"filter":False},
                    dashGridOptions={"rowSelection":"single","suppressRowClickSelection":True,
                                     "animateRows":False,"rowHeight":28,
                                     "getRowId":{"function":"params.data.symbol"}},
                    selectedRows={"ids":[selected_symbol]} if any(
                        r["symbol"]==selected_symbol for r in rows) else [],
                    persistence=False,
                    style={"height":"min(42vh, 440px)"},
                ),
                html.Small("Select a ticker to display it. Membership is unchanged."),
            ],className="find-membership-browser"),
        ],
        className="overlay-session-control",
    )


def _overlay_display_controls(html: Any, dcc: Any) -> Any:
    """Reusable chart controls, mounted once in the Graph Setups side panel."""

    return html.Div(
        [
            html.Fieldset(
                [
                    html.Legend("Hover"),
                    dcc.Checklist(
                        id="observation-overlay-detailed-hover",
                        options=[{"label": "Detailed hover", "value": "show"}],
                        value=[],
                    ),
                    html.Small("Hold Shift for bars and features."),
                ],
                className="overlay-session-control",
            ),
            html.Fieldset(
                [
                    html.Legend("Vertical axis"),
                    dcc.RadioItems(
                        id="observation-overlay-units",
                        options=[
                            {"label": "Price", "value": "price"},
                            {"label": "Percent", "value": "percent"},
                        ],
                        value="price",
                        className="overlay-units-control",
                    ),
                    html.Label(
                        [
                            html.Span("Candle price on click"),
                            dcc.RadioItems(
                                id="observation-overlay-candle-field",
                                options=[
                                    {"label": name.title(), "value": name}
                                    for name in ("open", "high", "low", "close")
                                ],
                                value="close",
                                className="overlay-candle-field",
                            ),
                        ]
                    ),
                    html.Button(
                        "Set 0% reference",
                        id="observation-overlay-set-reference",
                        className="control-button overlay-reference-button",
                    ),
                    html.Button(
                        "Reset to default 0% reference",
                        id="observation-overlay-reset-reference",
                        className="overlay-reset-button",
                    ),
                    html.Div(
                        id="observation-overlay-reference-label",
                        className="overlay-reference-label",
                    ),
                ],
                className="overlay-axis-control",
            ),
            html.Div(
                [
                    html.Strong("Quote points"),
                    html.Span("Display settings only; evidence is unchanged."),
                ],
                className="overlay-control-intro",
            ),
            *[
                _overlay_channel_control(html, dcc, channel)
                for channel in OVERLAY_CHANNELS
            ],
        ],
        className="overlay-display-controls",
        **{"aria-label": "Observation Overlay display controls"},
    )


def _status_text(status_counts: Mapping[str, int]) -> str:
    if not status_counts:
        return "No observations"
    return " · ".join(f"{name} {count:,}" for name, count in status_counts.items())


def _time_text(value: Any) -> str:
    if value is None:
        return "No events"
    return value.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " ET"


def _channel_cards(html: Any, view: QuoteDashboardView) -> list[Any]:
    if not view.channels:
        return [
            html.Div(
                "No sampling channels are active at this replay position.",
                className="empty-state",
            )
        ]
    return [
        html.Div(
            [
                html.Div(
                    [
                        html.Span(summary.channel.upper()),
                        html.Span(
                            f"r{summary.revision}",
                            className="revision-pill",
                        ),
                    ],
                    className="channel-card-title",
                ),
                html.Div(
                    f"{summary.member_count:,}",
                    className="channel-card-value",
                ),
                html.Div(
                    f"{summary.latest_count:,} observed · "
                    f"{_status_text(summary.status_counts)}",
                    className="channel-card-detail",
                ),
            ],
            className=f"channel-card channel-{summary.channel}",
        )
        for summary in view.channels
    ]


def _membership_price(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    return f"${value:,.4f}" if abs(value) < 1 else f"${value:,.2f}"


def _membership_inspector(
    html: Any, view: QuoteDashboardView, symbol: str | None, *,
    live_mode: bool = False, operator_enabled: bool = False,
) -> Any:
    """Show only evidence available at this replay time; never infer a block."""

    details = selected_symbol_details(view, symbol)
    if details is None:
        return html.Div(
            [
                html.H3("Symbol details"),
                html.P(
                    "Select a current member to inspect it. The selected symbol "
                    "may not yet have been admitted at this replay time."
                ),
            ],
            className="membership-details-empty",
        )

    band = details.highest_tier.title()
    status = details.security_status or "Unavailable"
    cap = (
        f"Approx. ${details.estimated_market_cap:,.0f} "
        "(latest quote × shares outstanding)"
        if details.estimated_market_cap is not None
        else "Unavailable in recorded quote"
    )
    change = (
        f"{details.change_from_close_percent:+.2f}%"
        if details.change_from_close_percent is not None
        else "Unavailable"
    )
    fields = (
        ("Membership", f"{band} · " + ", ".join(c.upper() for c in details.channels)),
        ("Revisions", ", ".join(f"{c.upper()} r{r}" for c, r in sorted(details.revisions.items()))),
        ("Last price", _membership_price(details.last_price)),
        ("Reference (quote close)", _membership_price(details.previous_close)),
        ("Change vs quote close", change),
        ("Volume", f"{details.volume:,}" if details.volume is not None else "Unavailable"),
        ("Today's open", _membership_price(details.day_open)),
        ("Today's range", f"{_membership_price(details.day_low)} – {_membership_price(details.day_high)}" if details.day_low is not None and details.day_high is not None else "Unavailable"),
        ("Estimated market cap", cap),
        ("Security status", status),
        ("Quote outcome", details.observation_status),
        ("Latest observation", f"{details.observed_at_et} via {details.latest_channel.upper()}" if details.observed_at_et and details.latest_channel else "No quote observed yet"),
        ("Promotion block", "Not recorded in this quote journal; status unknown"),
    )
    return html.Div(
        [
            html.Div(
                [
                    html.Div([html.H3(details.symbol), html.P(details.description or "Company name unavailable")]),
                    html.Span(band.upper(), className=f"membership-band membership-band-{details.highest_tier}"),
                ],
                className="membership-details-heading",
            ),
            html.Dl(
                [html.Div([html.Dt(label), html.Dd(value)]) for label, value in fields],
                className="membership-details-grid",
            ),
            html.P(
                (
                    (
                        "Real Time · committed observations may be delayed, incomplete "
                        "or stale. Membership requests require explicit Preview and "
                        "Confirm; the existing worker alone publishes revisions."
                        if operator_enabled else
                        "Real Time · read-only committed observations. The latest quote "
                        "may be delayed, incomplete, or stale. No manual membership "
                        "actions are enabled."
                    )
                    if live_mode else
                    "Historical · read-only. This information is from saved, "
                    "replay-causal observations; it is not a live price feed. "
                    "A rest-of-day suppression policy is not implied by an ordinary demotion."
                ),
                className="membership-details-note",
            ),
        ]
    )


def _membership_tier_grid(
    html: Any, dag: Any, tier: str,
    records: list[dict[str, Any]], *, drag_enabled: bool = False,
) -> Any:
    name = {"uni": "Uni only", "focus": "Focus only", "hot": "Hot"}[tier]
    return html.Section(
        [
            html.Div(
                [
                    html.H3(name),
                    html.Span(f"{len(records):,}", id=f"membership-{tier}-count", className="membership-tier-count"),
                ],
                className="membership-tier-heading",
            ),
            dag.AgGrid(
                id=f"membership-{tier}-grid",
                className="ag-theme-quartz-dark market-grid membership-symbol-grid",
                rowData=records,
                columnDefs=[
                    {"field": "symbol", "headerName": "Symbol", "minWidth": 95,
                     "flex": 1, "cellClass": "symbol-cell", "rowDrag": drag_enabled},
                    {"field": "last_price", "headerName": "Last", "type": "numericColumn",
                     "minWidth": 70, "flex": 1},
                ],
                defaultColDef={"sortable": True, "filter": False, "floatingFilter": False, "resizable": True},
                dashGridOptions={
                    "rowSelection": "single",
                    # The one selected row across all three grids is owned by
                    # the membership click callback, not by each grid alone.
                    "suppressRowClickSelection": True,
                    "animateRows": False,
                    # A drag must never reorder or mutate the recorded roster.
                    **({
                        "rowDragManaged": True,
                        "rowDragMultiRow": False,
                        "suppressMoveWhenRowDragging": True,
                        "suppressRowDrag": True,  # enabled by guarded JS binder
                    } if drag_enabled else {}),
                    "getRowId": {"function": "params.data.symbol"},
                    "tooltipShowDelay": 350,
                },
                selectedRows=[],
                persistence=False,
                style={"height": "min(46vh, 565px)"},
            ),
        ],
        className=f"membership-tier membership-tier-{tier}",
        id=f"membership-tier-{tier}",
    )


def _membership_search_tier(
    records: Mapping[str, list[dict[str, Any]]], query: str | None
) -> tuple[str, str | None]:
    """Resolve one exact ticker against exclusive effective-time tier lists."""
    symbol = (query or "").strip().upper()
    if not symbol or len(symbol) > 20:
        return symbol, None
    for tier in TIERS:
        if any(row.get("symbol") == symbol for row in records.get(tier, ())):
            return symbol, tier
    return symbol, None


def _membership_operator_controls(
    html: Any, dcc: Any, selected_symbol: str | None,
) -> Any:
    """Single Confirm after an explicit manual selection or drop preview."""
    return html.Section(
        [
            html.H3("Manual Membership · controlled", className="membership-inspector-title"),
            html.P(
                "Choose an action and destination, or drag a row. A preview appears "
                "automatically; Confirm is the only button required to queue "
                "a request. The existing worker decides whether to publish.",
                className="membership-details-note",
            ),
            html.Label(
                [
                    "Symbol",
                    dcc.Input(
                        id="operator-symbol",
                        type="text",
                        value=selected_symbol or "",
                        maxLength=20,
                        placeholder="Ticker, including outside Uni",
                        autoComplete="off",
                        debounce=True,
                        className="membership-search-input",
                    ),
                ],
                className="operator-field",
            ),
            html.Div(
                [
                    html.Label(
                        [
                            "Action",
                            dcc.Dropdown(
                                id="operator-action",
                                options=[
                                    {"label": "Promote", "value": "promote"},
                                    {"label": "Ordinary demote", "value": "demote"},
                                ],
                                value=None,
                                placeholder="Choose action",
                                clearable=False,
                            ),
                        ],
                        className="operator-field",
                    ),
                    html.Label(
                        [
                            "Target",
                            dcc.Dropdown(
                                id="operator-target",
                                options=[
                                    {"label": "Uni", "value": "uni"},
                                    {"label": "Focus", "value": "focus"},
                                    {"label": "Hot", "value": "hot"},
                                ],
                                value=None,
                                placeholder="Choose destination",
                                clearable=False,
                            ),
                        ],
                        className="operator-field",
                    ),
                ],
                className="operator-action-inputs",
            ),
            html.Div(
                "Choose an action and destination or drag a row to prepare a preview.",
                id="operator-preview-status",
                className="membership-search-status",
                role="status",
            ),
            html.Button(
                "Confirm and queue request",
                id="operator-confirm-button",
                n_clicks=0,
                disabled=True,
                className="control-button",
            ),
            html.Div(
                "No request queued.",
                id="operator-submit-status",
                className="membership-search-status",
                role="status",
            ),
            html.Div(
                "No worker receipt.",
                id="operator-receipt-status",
                className="membership-search-status",
                role="status",
            ),
            html.P(
                "Previews expire after 90 seconds and are rechecked against the "
                "current revision and worker heartbeat. If expired, reselect the "
                "action/destination or drag again. Ordinary demotion does not "
                "suppress later distinct automatic halt promotions.",
                className="membership-details-note",
            ),
        ],
        id="operator-controls-panel",
        className="membership-inspector operator-controls-panel",
    )


def _membership_panel(
    html: Any, dag: Any, dcc: Any, view: QuoteDashboardView,
    selected_symbol: str | None, *, live_mode: bool = False,
    operator_enabled: bool = False,
) -> Any:
    """Shared Membership layout; operator controls are Real Time opt-in only."""
    by_tier = membership_tier_records(view)
    return html.Section(
        [
            html.Div(
                [
                    html.Div([
                        html.H2("Membership explorer"),
                        html.P(
                            "Three exclusive tier lists and one shared Find. "
                            "Select a ticker to inspect it in Membership, Charts and Indicators."
                        ),
                    ]),
                    html.Span(
                        (
                            "REAL TIME · CONTROLLED" if operator_enabled
                            else "REAL TIME · READ-ONLY" if live_mode
                            else "HISTORICAL · READ-ONLY"
                        ),
                        className="membership-readonly",
                    ),
                ],
                className="membership-heading",
            ),
            html.P(
                "Each symbol appears in its highest tier: Uni only, Focus (not Hot), "
                "or Hot. Underlying membership remains nested: Hot ⊆ Focus ⊆ Uni.",
                className="membership-explanation",
            ),
            *(
                [
                    html.P(
                        "Drag a symbol by its grip into another tier to generate "
                        "a preview automatically. Only Confirm queues a request.",
                        className="membership-drag-instructions",
                    ),
                    html.Div(
                        "Preparing drag handles; manual fields preview automatically.",
                        id="membership-drag-status",
                        className="membership-drag-status",
                        role="status",
                    ),
                ] if operator_enabled else []
            ),
            html.Div(
                [
                    *[
                        _membership_tier_grid(
                            html, dag, tier, by_tier[tier],
                            drag_enabled=operator_enabled,
                        )
                        for tier in TIERS
                    ],
                    html.Div(
                        [
                            html.Section(
                                [
                                    html.H3("Find symbol", className="membership-search-title"),
                                    html.Div(
                                        [
                                            dcc.Input(
                                                id="membership-search-symbol",
                                                type="text",
                                                placeholder="Ticker",
                                                maxLength=20,
                                                autoComplete="off",
                                                n_submit=0,
                                                value=selected_symbol or "",
                                                className="membership-search-input",
                                            ),
                                            html.Button(
                                                "Find",
                                                id="membership-find-button",
                                                n_clicks=0,
                                                className="membership-find-button",
                                            ),
                                        ],
                                        className="membership-search-row",
                                    ),
                                ],
                                id="membership-search-panel",
                                className="membership-search-panel",
                            ),
                            html.Section(
                                [
                                    html.H3("Symbol details", className="membership-inspector-title"),
                                    html.Div(
                                        "Click a listed member or search by ticker.",
                                        id="membership-search-status",
                                        role="status",
                                        className="membership-search-status",
                                    ),
                                    html.Div(
                                        _membership_inspector(
                                            html, view, selected_symbol, live_mode=live_mode,
                                            operator_enabled=operator_enabled,
                                        ),
                                        id="membership-symbol-inspector",
                                    ),
                                ],
                                id="membership-inspector-panel",
                                className="membership-inspector",
                                **{"aria-label": "Selected symbol information"},
                            ),
                            *(
                                [_membership_operator_controls(html, dcc, selected_symbol)]
                                if operator_enabled else []
                            ),
                        ],
                        id="membership-lookup-column",
                        className="membership-lookup-column",
                    ),
                ],
                className="membership-tier-columns",
            ),
            html.P(
                (
                    (
                        "Controlled actions automatically show Preview; a separate "
                        "Confirm is required to queue the request. Recorded rosters "
                        "are never edited directly."
                        if operator_enabled else
                        "Real Time is observing committed journal evidence; manual "
                        "Membership actions remain disabled in this experimental viewer."
                    )
                    if live_mode else
                    "Historical membership is read-only; no drag, admission, "
                    "Preview, Confirm, or membership write actions are available."
                ),
                className="membership-editing-note",
            ),
        ],
        className="membership-explorer",
    )


def _overlay_description(
    overlay: ObservationOverlayData, *, live_mode: bool = False
) -> str:
    if overlay.cache is not None and overlay.cache.provider == "Massive":
        return "Historical · Massive unadjusted minute OHLCV aggregated to five minutes; Schwab quotes and membership. Bars visible at interval completion."
    if overlay.historical_evidence_note is not None:
        phase = (" Completed-session retrospective halt reconstruction."
                 if overlay.historical_halt_intervals is not None
                 else " Before close: causal Nasdaq receipt history only.")
        return "Historical evidence completion: "+overlay.historical_evidence_note+phase
    if live_mode and overlay.cache is None:
        return "Read-only committed quote and Membership evidence; no matching five-minute OHLCV cache."
    if overlay.candles:
        return "Completed five-minute OHLCV with replay-causal quote and membership evidence."
    if overlay.cache is not None:
        return "No completed five-minute candles at this replay time; quote and membership evidence only."
    return "Quote-only historical view: no matching OHLCV cache for this symbol and date."


def _observation_overlay_panel(
    html: Any,
    dcc: Any,
    overlay: ObservationOverlayData, *, live_mode: bool = False,
) -> Any:
    view = build_observation_overlay_view(overlay)
    return html.Section(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.H2(
                                f"Observation Overlay · {view.symbol}",
                                id="observation-overlay-title",
                            ),
                            html.P(
                                _overlay_description(overlay, live_mode=live_mode),
                                id="observation-overlay-description",
                            ),
                        ]
                    ),
                    html.Span(
                        view.current_band_label,
                        id="observation-overlay-band",
                        className="overlay-band",
                        style={
                            "borderColor": view.current_band_color,
                            "color": view.current_band_color,
                        },
                    ),
                ],
                className="overlay-heading",
            ),
            html.Div(
                [
                    html.Span(
                        view.replay_time_et_text,
                        id="observation-overlay-as-of",
                    ),
                    html.Span(
                        view.evidence_text,
                        id="observation-overlay-evidence",
                    ),
                ],
                className="overlay-metadata",
            ),
            html.Div(
                [
                    dcc.Graph(
                        id="observation-overlay-chart",
                        figure=build_observation_overlay_figure(
                            overlay, off_hours=False
                        ),
                        config={
                            "displaylogo": False,
                            "responsive": True,
                            "scrollZoom": True,
                        },
                        className="overlay-chart",
                    ),
                ],
                className="overlay-workspace",
            ),
        ],
        id="observation-overlay-panel",
        className="overlay-panel",
        **{"aria-label": f"Observation Overlay for {view.symbol}"},
    )


def _column_definitions() -> list[dict[str, Any]]:
    return [
        {
            "field": "symbol",
            "headerName": "Symbol",
            "pinned": "left",
            "width": 112,
            "cellClass": "symbol-cell",
        },
        {
            "field": "channels",
            "headerName": "Channels",
            "width": 150,
            "cellClass": "channel-cell",
        },
        {
            "field": "uni_revision",
            "headerName": "Uni",
            "headerTooltip": (
                "Active Uni membership revision; blank means the symbol "
                "is not currently in Uni."
            ),
            "width": 88,
        },
        {
            "field": "focus_revision",
            "headerName": "Focus",
            "headerTooltip": (
                "Active Focus membership revision; blank means the symbol "
                "is not currently in Focus."
            ),
            "width": 94,
        },
        {
            "field": "hot_revision",
            "headerName": "Hot",
            "headerTooltip": (
                "Active Hot membership revision; blank means the symbol "
                "is not currently in Hot."
            ),
            "width": 88,
        },
        {
            "field": "status",
            "headerName": "Status",
            "width": 126,
            "cellClassRules": {
                "status-quote": "params.value === 'quote'",
                "status-invalid": "params.value === 'invalid'",
                "status-missing": "params.value === 'missing'",
                "status-error": "params.value === 'request_error'",
            },
        },
        {
            "field": "latest_channel",
            "headerName": "Latest via",
            "headerTooltip": (
                "Sampling channel that supplied the newest displayed " "observation."
            ),
            "width": 112,
        },
        {
            "field": "last_price",
            "headerName": "Last",
            "type": "numericColumn",
            "width": 112,
        },
        {
            "field": "bid_price",
            "headerName": "Bid",
            "type": "numericColumn",
            "width": 104,
        },
        {
            "field": "ask_price",
            "headerName": "Ask",
            "type": "numericColumn",
            "width": 104,
        },
        {
            "field": "mark",
            "headerName": "Mark",
            "headerTooltip": (
                "Schwab mark price from the newest displayed quote " "observation."
            ),
            "type": "numericColumn",
            "width": 104,
        },
        {
            "field": "total_volume",
            "headerName": "Volume",
            "type": "numericColumn",
            "width": 132,
        },
        {
            "field": "observed_at_et",
            "headerName": "Observed ET",
            "width": 224,
        },
        {
            "field": "exchange",
            "headerName": "Exchange",
            "width": 112,
        },
        {
            "field": "description",
            "headerName": "Description",
            "minWidth": 260,
            "flex": 1,
        },
    ]


def _control_values(
    replay: DashboardReplaySnapshot, *, live_mode: bool = False,
) -> tuple[str, bool, bool, bool, str, str, str, str, dict[str, str]]:
    if live_mode:
        return ("Play", True, True, True, "Following journal",
                "replay-status", _time_text(replay.replay_time_utc),
                f"{replay.applied_event_count:,} committed events",
                {"width": "0%"})
    status = replay.status
    status_label = (
        "Playing"
        if status is DashboardReplayStatus.PLAYING
        else (
            "End of recorded data"
            if status is DashboardReplayStatus.COMPLETE
            else (
                "Ready"
                if (
                    replay.applied_event_count == 0
                    and replay.replay_time_utc == replay.first_event_time_utc
                )
                else "Paused"
            )
        )
    )
    percent = replay.progress_fraction * 100.0
    return (
        "Pause" if status is DashboardReplayStatus.PLAYING else "Play",
        status is DashboardReplayStatus.COMPLETE,
        status is not DashboardReplayStatus.PAUSED,
        status is not DashboardReplayStatus.PLAYING,
        status_label,
        f"replay-status status-{status.value}",
        _time_text(replay.replay_time_utc),
        (
            f"{replay.applied_event_count:,} / "
            f"{replay.total_event_count:,} events · {percent:.1f}%"
        ),
        {"width": f"{percent:.3f}%"},
    )


def _parse_seek_time_utc(
    session_date: date,
    value: str | None,
) -> datetime:
    """Parse an ET wall-clock second as an inclusive replay cutoff."""

    text = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d", text) is None:
        raise ValueError("Seek time must use HH:MM:SS ET.")
    hour, minute, second = (int(part) for part in text.split(":"))
    target_et = datetime.combine(
        session_date,
        time(hour, minute, second, 999_999),
        tzinfo=ET,
    )
    return target_et.astimezone(timezone.utc)


def _acquisition_health_panel(html: Any, status: dict[str, Any]) -> list[Any]:
    """Operational wall-clock state stays separate from replay projections."""
    if status["state"] == "UNAVAILABLE" and not status.get("channels"):
        return [
            html.P(
                [
                    html.Strong("Acquisition health · not attached"),
                    " · This experimental replay has no matching wall-clock "
                    "health report. Replay data is unaffected. To inspect "
                    "historical collection health, supply "
                    "--polling-health-directory when launching the viewer.",
                ],
                className="acquisition-health-unavailable",
            )
        ]
    current = status["state"] == "CURRENT"
    observed = status.get("observed_at_utc")
    rows = []
    for channel, info in status.get("channels", {}).items():
        committed = info.get("last_committed_slot_utc")
        rows.append(html.Tr([
            html.Td(channel.upper()), html.Td(info["state"] if current else "Last reported: " + info["state"]),
            html.Td(_time_text(datetime.fromisoformat(committed)) if committed else "None"),
            html.Td(str(info.get("missing_slot_count", 0))),
            html.Td(info.get("reason", "") + f" · Request errors: {info.get('latest_outcomes', {}).get('request_error', 0)}"),
        ]))
    detail = status["reason"]
    if status.get("journal_error"):
        detail += " Journal read failed: " + status["journal_error"]
    if status.get("process_inspection", {}).get("error"):
        detail += " Process inspection: " + status["process_inspection"]["error"]
    return [
        html.H3("Acquisition health · " + status["state"]),
        html.P("Current monitor information uses wall-clock time and is separate from replay time."),
        html.P(detail),
        html.P("Last completed health check: " + (_time_text(datetime.fromisoformat(observed)) if observed else "unavailable")),
        html.Table([html.Thead(html.Tr([html.Th(x) for x in ("Channel", "State", "Last committed slot", "Missing slots", "Details")])),
                    html.Tbody(rows)]),
    ]


def create_quote_dashboard(
    controller: QuoteDashboardReplayController,
    *,
    request_server_stop: Callable[[], None] | None = None,
    acquisition_health_reader: Callable[[], dict[str, Any]] | None = None,
    live_refresh: Callable[[], tuple[int, str]] | None = None,
    live_mode: bool = False,
    live_symbol_selection_sink: Callable[[str], None] | None = None,
    historical_refresh: Callable[[], tuple[bool, str]] | None = None,
    historical_sessions: Any | None = None,
    operator_actions: Any | None = None,
    synthetic_operator_demo: bool = False,
    indicator_session_bounds: tuple[datetime, datetime] | None = None,
    indicator_baseline_lookup: Callable[[str, date], PreparedBaseline | None] | None = None,
    stored_indicator_catalog: Any | None = None,
    information_reader: Callable[[], Sections] | None = None,
) -> Any:
    """Create a local interactive dashboard for one replay controller."""

    try:
        import dash_ag_grid as dag
        from dash import (
            Dash,
            ClientsideFunction,
            Input,
            Output,
            State,
            ctx,
            dcc,
            html,
            no_update,
        )
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Dash dependencies are not installed. Run: " "python -m pip install -e ."
        ) from exc

    if stored_indicator_catalog is not None and live_mode:
        raise ValueError("Completed stored indicator attachment is Historical only")
    if live_mode and live_refresh is None:
        raise ValueError("Real Time dashboard requires a read-only committed event source")
    if operator_actions is not None and not live_mode:
        raise ValueError("Manual operator actions are not permitted in Historical or Backtest")
    if live_symbol_selection_sink is not None and not live_mode:
        raise ValueError("OHLCV capture selection requires explicitly enabled Real Time")
    if historical_refresh is not None and live_mode:
        raise ValueError("Historical acquisition attachment is separate from Real Time")
    if historical_sessions is not None and (live_mode or historical_sessions is not controller):
        raise ValueError("Date selection requires the explicit Historical workspace controller")
    operator_enabled = operator_actions is not None
    if synthetic_operator_demo and not (live_mode and operator_enabled):
        raise ValueError("Synthetic operator labeling requires controlled Real Time")
    operator_token = secrets.token_urlsafe(32) if operator_enabled else None
    replay = controller.snapshot()
    if historical_refresh is not None and replay.observation_overlay is None:
        raise ValueError("Historical acquisition attachment requires an Overlay")
    view = build_quote_dashboard_view(replay.state)
    controls = _control_values(replay, live_mode=live_mode)
    indicator_open, indicator_close = indicator_session_bounds or (None, None)
    # The workspace belongs to the selected chart, not to a saved-series attachment.
    with_indicator_plot = replay.observation_overlay is not None or stored_indicator_catalog is not None

    def indicator_children(overlay: ObservationOverlayData | None, rolling_seconds: int = DEFAULT_ROLLING_SECONDS) -> list[Any]:
        if (overlay is not None and stored_indicator_catalog is not None
                and getattr(stored_indicator_catalog,"has_massive_inputs",False) is True
                and stored_indicator_catalog.massive_inputs_for(overlay.symbol,overlay.session_date) is not None):
            from mb_market_data.indicator_view import mixed_indicator_children
            # Only quote-only auxiliaries come from the calculated snapshot.
            quote_snapshot=build_volume_indicator_snapshot(
                replace(overlay,cache=None,candles=()),
                session_open=indicator_open,session_close=indicator_close,
                rolling_seconds=rolling_seconds)
            try:
                return mixed_indicator_children(html,overlay,quote_snapshot,stored_indicator_catalog,
                                                rolling_seconds=rolling_seconds)
            except (OSError,ValueError,sqlite3.DatabaseError) as error:
                return [html.H2("Indicators · "+overlay.symbol),
                        html.P("Stored indicator evidence unavailable: "+str(error),id="stored-indicator-context")]
        baseline = None
        baseline_error = None
        if overlay is not None and indicator_baseline_lookup is not None:
            try:
                baseline = indicator_baseline_lookup(overlay.symbol, overlay.session_date)
            except (OSError, ValueError, sqlite3.DatabaseError) as error:
                baseline_error = str(error)
        opens, closes = historical_sessions.current.bounds if historical_sessions is not None else (indicator_open,indicator_close)
        snapshot = (
            build_volume_indicator_snapshot(
                overlay,
                session_open=opens,
                session_close=closes,
                live_mode=live_mode,
                evaluation_time_utc=datetime.now(timezone.utc) if live_mode else None,
                baseline=baseline,
                baseline_error=baseline_error,
                rolling_seconds=rolling_seconds,
            )
            if overlay is not None else None
        )
        children = volume_indicator_children(html, snapshot, live_mode=live_mode,
                                             selectable=with_indicator_plot)
        if stored_indicator_catalog is not None:
            from mb_market_data.overlay_stored_indicators import stored_indicator_summary
            try:
                children.append(stored_indicator_summary(html,stored_indicator_catalog,overlay,
                                                        rolling_seconds=rolling_seconds))
            except (OSError,ValueError,sqlite3.DatabaseError) as error:
                children.append(html.P("Stored indicator attachment: "+str(error),
                                       id="stored-indicator-context"))
        return children

    if with_indicator_plot:
        from mb_market_data.overlay_stored_indicator_view import stored_plot_panel, default_plot_target

    app = Dash(
        __name__,
        title="MasterBot Market State",
        assets_folder=str(ASSETS_DIRECTORY),
    )
    if historical_sessions is not None:
        # Serialize local Dash updates while a dated context is replaced, so
        # callbacks cannot mix the controller with another day's metadata.
        from flask import g, request
        @app.server.before_request
        def lock_historical_workspace():
            if request.path.endswith("/_dash-update-component"):
                historical_sessions.lock.acquire()
                g.mb_historical_lock=True

        @app.server.teardown_request
        def unlock_historical_workspace(_error):
            if g.pop("mb_historical_lock",False):
                historical_sessions.lock.release()

    app.index_string = """<!DOCTYPE html>
<html lang="en">
  <head>
    {%metas%}
    <title>{%title%}</title>
    {%favicon%}
    <link rel="icon" type="image/svg+xml" href="/assets/favicon.svg">
    {%css%}
  </head>
  <body>
    {%app_entry%}
    <footer>{%config%}{%scripts%}{%renderer%}</footer>
  </body>
</html>"""

    def information_sections() -> Sections:
        current = controller.snapshot()
        session = [
            ("Current date (ET)", datetime.now(ET).date().isoformat()),
            ("Loaded session date", str(current.state.session_date) if current.state.session_date else NOT_RECORDED),
            ("Mode", "Real Time" if live_mode else "Historical / replay"),
            ("Status", ("Operator controls enabled" if operator_enabled else "Committed read-only")
             if live_mode else current.status.value),
            ("Evidence timing", "Membership at effective time · quotes at acquisition completion · candles at interval completion"),
        ]
        extra = information_reader() if information_reader is not None else [
            ("Overlay", [("Launch provenance", NOT_RECORDED)]),
            ("Polling", [("Saved provenance", NOT_RECORDED)]),
        ]
        return [("Session", session), *extra]

    def information_rows(rows: list[tuple[str, str]]) -> list[Any]:
        return [
            component
            for label, value in rows
            for component in (html.Dt(label), html.Dd(value))
        ]

    def information_group(heading: str, children: list[Any], key: str) -> Any:
        expanded = heading.casefold() in {"session", "overlay", "polling evidence"}
        return html.Details(
            [html.Summary(heading), *children],
            id="information-group-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24],
            open=expanded,
            className="information-group",
            **{"data-information-key": key, "data-information-default-open": "true" if expanded else "false"},
        )

    def information_children(sections: Sections) -> list[Any]:
        groups = []
        occurrences: dict[str, int] = {}
        for heading, rows in sections:
            # A restarted worker has a new run ID even when its channel title
            # is identical. Never let its arrival reset a different section.
            run_id = dict(rows).get("Run ID") if heading.startswith("Polling run:") else None
            if run_id:
                key = "run:" + run_id
            else:
                occurrence = occurrences.get(heading, 0)
                occurrences[heading] = occurrence + 1
                key = f"section:{heading}:{occurrence}"
            groups.append(information_group(
                heading, [html.Dl(information_rows(rows), className="sidebar-information-list")], key,
            ))
        return groups

    initial_information = information_sections()
    if historical_sessions is not None:
        from mb_market_data.overlay_historical_sessions import disabled_days as historical_disabled_days

    app.layout = html.Main(
        [
            dcc.Interval(
                id="replay-tick",
                interval=250,
                disabled=controls[3],
            ),
            *([dcc.Interval(id="acquisition-health-tick", interval=5_000)] if acquisition_health_reader else []),
            *([dcc.Interval(id="live-tail-tick", interval=5_000)] if live_mode else []),
            *([dcc.Interval(id="historical-refresh-tick", interval=3_000),
               dcc.Store(id="historical-refresh-count", data=-1)]
              if historical_refresh is not None else []),
            *([dcc.Store(
                id="live-refresh-count",
                data={"event_count": replay.applied_event_count, "refresh": -1},
            )] if live_mode else []),
            *(
                [
                    dcc.Store(id="operator-csrf", data=operator_token),
                    dcc.Store(id="operator-proposal"),
                    dcc.Store(id="operator-command"),
                    dcc.Store(id="operator-follow-request"),
                    dcc.Store(id="operator-follow-seen"),
                    dcc.Store(id="membership-drag-request"),
                    dcc.Store(id="operator-drag-intent"),
                    dcc.Store(id="membership-drag-binding-status"),
                    dcc.Store(id="membership-drag-diagnostic"),
                    dcc.Interval(id="operator-receipt-tick", interval=3_000),
                ] if operator_enabled else []
            ),
            *([dcc.Store(id="historical-session-key",data=historical_sessions.key)]
              if historical_sessions is not None else []),
            dcc.Store(
                id="rendered-event-count",
                data=replay.applied_event_count,
            ),
            dcc.Store(
                id="membership-selected-symbol",
                data=(replay.observation_overlay.symbol if replay.observation_overlay is not None else None),
            ),
            dcc.Store(
                id="theme-preference",
                data="dark",
                storage_type="local",
            ),
            *([dcc.Store(id="stored-indicator-plot-target",
                         data=default_plot_target(stored_indicator_catalog))]
              if with_indicator_plot else []),
            dcc.Store(id="observation-overlay-reference"),
            dcc.Store(id="observation-overlay-reference-mode", data=False),
            dcc.Store(id="observation-overlay-viewport"),
            dcc.Store(id="observation-overlay-shift-hover", data=False),
            dcc.Interval(id="information-refresh-tick", interval=30_000),
            dcc.Store(
                id="activity-section",
                data="graph" if replay.observation_overlay is not None else "information",
            ),
            *(
                [
                    html.Div(
                        "OFFLINE SYNTHETIC MEMBERSHIP DEMO · FABRICATED QUOTES · "
                        "NO SCHWAB / NO PRODUCTION JOURNAL · "
                        "ALL REQUESTS GO TO A TEMPORARY SYNTHETIC WORKER",
                        id="synthetic-operator-banner",
                        className="synthetic-operator-banner",
                        role="status",
                    )
                ] if synthetic_operator_demo else []
            ),
            html.Header(
                [
                    html.Div(
                        [
                            html.Div("MB", className="brand-mark"),
                            html.Div(
                                [
                                    html.H1("Market State"),
                                    html.Div(
                                        (
                                            (
                                                "OFFLINE SYNTHETIC · controlled Membership"
                                                if synthetic_operator_demo else "Real Time · committed journal"
                                            )
                                            if live_mode else "Interactive exact-day replay"
                                        ),
                                        className="mode-label",
                                    ),
                                ]
                            ),
                        ],
                        className="brand-lockup",
                    ),
                    html.Div(
                        [
                            *(
                                [
                                    html.Button(
                                        "Stop server",
                                        id="server-stop",
                                        className=("theme-toggle server-stop-button"),
                                        title=(
                                            "Gracefully stop this local "
                                            "dashboard server"
                                        ),
                                    ),
                                    dcc.ConfirmDialog(
                                        id="server-stop-confirm",
                                        message=("Stop the local dashboard server?"),
                                    ),
                                    html.Span(
                                        "",
                                        id="server-stop-status",
                                        className="server-stop-status",
                                        **{"aria-live": "polite"},
                                    ),
                                ]
                                if request_server_stop is not None
                                else []
                            ),
                            html.Button(
                                "Light mode",
                                id="theme-toggle",
                                className="theme-toggle",
                                title=(
                                    "Switch display theme; printing always "
                                    "uses the light print theme"
                                ),
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        (
                                            view.session_date.isoformat()
                                            if view.session_date
                                            else "No session"
                                        ),
                                        className="session-date",
                                        **({"id":"historical-loaded-date"} if historical_sessions is not None else {}),
                                    ),
                                    html.Div(
                                        f"State as of {view.as_of_et_text}",
                                        id="state-as-of",
                                        className="as-of",
                                    ),
                                ],
                                className="session-identity",
                            ),
                        ],
                        className="session-tools",
                    ),
                ],
                className="topbar",
            ),
            html.Nav(
                [
                    _activity_button(html, "information", "ⓘ", "Information", active=replay.observation_overlay is None),
                    _activity_button(html, "find", "", "Find", active=False, asset_url=app.get_asset_url("find_icon_8db0c2.webp")),
                    _activity_button(html, "graph", "▥", "Graph Setups", active=replay.observation_overlay is not None),
                    _activity_button(html, "replay", "◷", "Time Controls", active=False),
                    _activity_button(html, "backtest", "◇", "Backtest Settings", active=False),
                    _activity_button(html, "trading", "$", "Trading", active=False),
                ],
                className="activity-rail",
                **{"aria-label": "Overlay activity bar"},
            ),
            html.Div([
            html.Aside(
                [
                    html.Section(
                        [
                            html.Div([
                                html.H2("Information"),
                                html.Div([
                                    html.Span("Copy information"),
                                    dcc.Clipboard(id="information-copy", content=copy_information([
                                        ("Session", [("Chart symbol", replay.observation_overlay.symbol if replay.observation_overlay is not None else "None loaded"), *initial_information[0][1]]),
                                        *initial_information[1:],
                                    ])),
                                ], className="information-copy-control"),
                            ], className="information-heading"),
                            information_group(
                                "Session",
                                [
                                    html.Dl([
                                        html.Dt("Chart symbol"),
                                        html.Dd(replay.observation_overlay.symbol if replay.observation_overlay is not None else "None loaded", id="chart-symbol-current"),
                                    ], className="sidebar-information-list information-session-symbol"),
                                    html.Dl(
                                        information_rows(initial_information[0][1]),
                                        id="information-session-content",
                                        className="sidebar-information-list",
                                    ),
                                ],
                                "section:Session:0",
                            ),
                            html.Div(information_children(initial_information[1:]), id="information-content"),
                        ],
                        id="sidebar-information",
                        className="side-section",
                        style={"display": "none" if replay.observation_overlay is not None else "block"},
                    ),
                    html.Section(
                        [
                            html.H2("Find"),
                            _find_controls(
                                html, dcc, dag, replay.observation_overlay.symbol
                                if replay.observation_overlay is not None else None,
                                membership_tier_records(view),
                            ),
                        ],
                        id="sidebar-find",
                        className="side-section",
                        style={"display": "none"},
                    ),
                    html.Section(
                        [
                            html.H2("Graph Setups"),
                            _overlay_display_controls(html, dcc) if replay.observation_overlay is not None
                            else html.P("Load a session with Observation Overlay evidence to configure a chart."),
                        ],
                        id="sidebar-graph",
                        className="side-section",
                        style={"display": "block" if replay.observation_overlay is not None else "none"},
                    ),
                    html.Section(
                        [
                            html.H2("Backtest Settings"),
                            html.P("Reserved for a future, separately qualified backtesting workflow. No backtest executes here."),
                        ],
                        id="sidebar-backtest",
                        className="side-section",
                        style={"display": "none"},
                    ),
                    html.Section(
                        [
                            html.H2("Trading"),
                            html.P("Reserved for future work. This Overlay cannot place or simulate orders."),
                        ],
                        id="sidebar-trading",
                        className="side-section",
                        style={"display": "none"},
                    ),
                ],
                id="overlay-sidebar",
                className="overlay-sidebar",
                **{"aria-label": "Selected activity controls"},
            ),
            html.Section(
                [
                    html.H2("Time Controls", className="side-section-title"),
                    html.Div(
                        [
                            html.H2("Workspace mode", className="workspace-mode-heading"),
                            dcc.RadioItems(
                                id="workspace-mode",
                                options=[
                                    {"label": "Real Time", "value": "real-time", "disabled": not live_mode},
                                    {"label": "Historical", "value": "historical", **({"disabled": True} if live_mode else {})},
                                    {"label": "Backtest", "value": "backtest", "disabled": True},
                                ],
                                value="real-time" if live_mode else "historical",
                                inline=True,
                                className="workspace-mode-control",
                            ),
                            html.P(
                                "Following the attached live session. Calendar and replay controls are disabled."
                                if live_mode else
                                "Real Time requires a separately validated live-session attachment.",
                                className="workspace-mode-note",
                            ),
                        ],
                        className="workspace-mode-picker",
                    ),
                    *([
                        html.Div([
                            html.Label("Session date",htmlFor="historical-date-picker"),
                            html.Div([
                                html.Button("‹",id="historical-date-prev",className="control-button",
                                            title="Disabled during Real Time",disabled=True),
                                dcc.DatePickerSingle(id="historical-date-picker",
                                    date=str(replay.state.session_date) if replay.state.session_date else None,
                                    display_format="YYYY-MM-DD",clearable=False,disabled=True,
                                    className="historical-date-picker"),
                                html.Button("›",id="historical-date-next",className="control-button",
                                            title="Disabled during Real Time",disabled=True),
                            ],className="historical-date-row"),
                        ],className="historical-date-controls")
                    ] if live_mode else []),
                    *([
                        html.Div([
                            html.Label("Historical session date",htmlFor="historical-date-picker"),
                            html.Div([
                                html.Button("‹",id="historical-date-prev",className="control-button",
                                            title="Previous available session",
                                            disabled=historical_sessions.adjacent(-1) is None),
                                dcc.DatePickerSingle(id="historical-date-picker",
                                    date=str(historical_sessions.current.day),
                                    min_date_allowed=historical_sessions.days[0],
                                    max_date_allowed=historical_sessions.days[-1],
                                    disabled_days=historical_disabled_days(historical_sessions.days),
                                    initial_visible_month=str(historical_sessions.current.day),
                                    display_format="YYYY-MM-DD",month_format="MMMM YYYY",
                                    with_portal=True,clearable=False,stay_open_on_select=False,
                                    first_day_of_week=1,className="historical-date-picker"),
                                html.Button("›",id="historical-date-next",className="control-button",
                                            title="Next available session",
                                            disabled=historical_sessions.adjacent(1) is None),
                            ],className="historical-date-row"),
                            dcc.Loading(html.Div(
                                f"{len(historical_sessions.days)} available completed sessions",
                                id="historical-date-status",className="historical-date-status",
                                role="status"),type="circle"),
                        ],className="historical-date-controls")
                    ] if historical_sessions is not None else []),
                    html.Div(
                        [
                            html.Button(
                                controls[0],
                                id="replay-toggle",
                                disabled=controls[1],
                                className="control-button control-primary",
                            ),
                            html.Button(
                                "Step",
                                id="replay-step",
                                disabled=controls[2],
                                className="control-button",
                            ),
                            html.Button(
                                "Restart",
                                id="replay-restart",
                                disabled=live_mode,
                                className="control-button",
                            ),
                            html.Label(
                                [
                                    html.Span("Seek time ET"),
                                    dcc.Input(
                                        id="replay-seek-time",
                                        disabled=live_mode,
                                        type="text",
                                        placeholder="HH:MM:SS",
                                        maxLength=8,
                                        debounce=True,
                                        className="replay-seek-input",
                                    ),
                                ],
                                className="seek-control",
                                title=(
                                    "Seek within this journal day using " "Eastern Time"
                                ),
                            ),
                            html.Button(
                                "Seek",
                                id="replay-seek",
                                disabled=live_mode,
                                className="control-button",
                            ),
                        ],
                        className="button-row",
                    ),
                    html.Label(
                        [
                            html.Span("Replay speed"),
                            dcc.Dropdown(
                                id="replay-speed",
                                options=[
                                    {
                                        "label": "1× real time",
                                        "value": 1,
                                    },
                                    {"label": "10×", "value": 10},
                                    {
                                        "label": "60× · ~6½ min",
                                        "value": 60,
                                    },
                                    {
                                        "label": "390× · ~1 min",
                                        "value": 390,
                                    },
                                ],
                                value=replay.speed,
                                disabled=live_mode,
                                clearable=False,
                                searchable=False,
                                className="replay-speed-dropdown",
                            ),
                        ],
                        className="speed-control",
                    ),
                    html.Div(
                        [
                            html.Div(
                                [
                                    html.Span(
                                        controls[4],
                                        id="replay-status",
                                        className=controls[5],
                                    ),
                                    html.Strong(
                                        controls[6],
                                        id="replay-clock",
                                    ),
                                ],
                                className="replay-readout",
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        id="replay-progress-fill",
                                        className="replay-progress-fill",
                                        style=controls[8],
                                    )
                                ],
                                className="replay-progress-track",
                            ),
                            html.Div(
                                controls[7],
                                id="replay-progress-label",
                                className="progress-label",
                            ),
                        ],
                        className="replay-position",
                    ),
                ],
                id="replay-controls-panel",
                className="replay-controls replay-controls-live" if live_mode else "replay-controls",
                style={"display": "none"},
                **{"aria-label": "Replay controls"},
            ),
            ], id="activity-panel-slot", className="activity-panel-slot", **{"aria-hidden": "false"}),
            html.Div(
                [
                    html.Section(
                        [
                            html.Div(
                                [
                                    html.Strong(
                                        (
                                            (
                                                "SYNTHETIC DEMO · controlled Membership"
                                                if synthetic_operator_demo else "Real Time · controlled Membership"
                                            )
                                            if operator_enabled else "Real Time · committed read-only"
                                        )
                                        if live_mode else "Historical · read-only",
                                        className="workspace-mode-status",
                                    ),
                                    html.Span(
                                        (
                                            (
                                                (
                                                    "DISPOSABLE SYNTHETIC DATA / WORKER. No live Schwab "
                                                    "quotes and no production membership commands. "
                                                    "Preview and Confirm affect the temporary test journal."
                                                    if synthetic_operator_demo else
                                                    "Commit-only quote stream; operator requests require "
                                                    "explicit Preview and Confirm and existing worker authority. "
                                                    "Saved phase does not verify liveness."
                                                )
                                                if operator_enabled else
                                                "Live process not verified. Saved controller phase "
                                                "does not prove liveness. Historical mode uses a "
                                                "separately launched viewer; operator actions disabled."
                                            )
                                            if live_mode else
                                            "Real Time requires an explicit validated daily attachment; "
                                            "Backtest remains disabled."
                                        ),
                                        className="workspace-mode-note",
                                    ),
                                    *(
                                        [
                                            html.Div(
                                                "Checking committed journal progress…",
                                                id="live-data-status",
                                                className="workspace-mode-note",
                                            )
                                        ] if live_mode else []
                                    ),
                                    *([html.Div("Historical acquisition: checking separate service…",
                                                id="historical-acquisition-status",
                                                className="workspace-mode-note")]
                                      if historical_refresh is not None else []),
                                ],
                                className="workspace-mode-context",
                            ),
                        ],
                        className="workspace-context-bar",
                        **{"aria-label": "Workspace operating mode"},
                    ),
                    dcc.Tabs(
                        id="dashboard-tabs",
                        value="monitor",
                        className="dashboard-tabs",
                        children=[
                            dcc.Tab(
                                label="Membership",
                                value="membership",
                                className="dashboard-tab",
                                selected_className="dashboard-tab-selected",
                                children=[
                                    _membership_panel(
                                        html,
                                        dag,
                                        dcc,
                                        view,
                                        replay.observation_overlay.symbol if replay.observation_overlay is not None else None,
                                        live_mode=live_mode,
                                        operator_enabled=operator_enabled,
                                    ),
                                ],
                            ),
                            *(
                                [
                                    dcc.Tab(
                                        label="Charts",
                                        value="charts",
                                        className="dashboard-tab",
                                        selected_className="dashboard-tab-selected",
                                        children=[
                                            _observation_overlay_panel(
                                                html,
                                                dcc,
                                                replay.observation_overlay,
                                                live_mode=live_mode,
                                            )
                                        ],
                                    )
                                ]
                                if replay.observation_overlay is not None
                                else [
                                    dcc.Tab(
                                        label="Charts",
                                        value="charts",
                                        className="dashboard-tab",
                                        selected_className="dashboard-tab-selected",
                                        children=[html.P("No Observation Overlay evidence was loaded for this session.", className="empty-state")],
                                    )
                                ]
                            ),
                            dcc.Tab(
                                label="Indicators",
                                value="indicators",
                                className="dashboard-tab",
                                selected_className="dashboard-tab-selected",
                                children=[
                                    html.Div([
                                        html.Div([
                                            *([html.Div([
                                                html.Label("Indicator #1 rolling window (seconds)", htmlFor="indicator-rolling-seconds"),
                                                dcc.RadioItems(
                                                    id="indicator-rolling-seconds",
                                                    options=[{"label": str(n), "value": n} for n in ROLLING_SECONDS_OPTIONS],
                                                    value=DEFAULT_ROLLING_SECONDS, inline=True,
                                                    labelStyle={"marginRight": "1rem"},
                                                ),
                                            ], className="indicator-panel")] if not with_indicator_plot else []),
                                            html.Section(
                                                indicator_children(replay.observation_overlay),
                                                id="indicators-panel",
                                                className="indicator-panel",
                                                **{"aria-label": "Volume indicators for the displayed chart symbol"},
                                            ),
                                        ],id="indicator-workspace-summary",className="indicator-workspace-summary"),
                                        *([stored_plot_panel(html,dcc,stored_indicator_catalog,
                                                             replay.observation_overlay,live_mode=live_mode)]
                                          if with_indicator_plot else []),
                                    ],id="indicator-workspace",
                                      className=("indicator-workspace indicator-workspace-with-plot"
                                                 if with_indicator_plot else "indicator-workspace")),
                                ],
                            ),
                            dcc.Tab(
                                label="Monitor",
                                value="monitor",
                                className="dashboard-tab",
                                selected_className="dashboard-tab-selected",
                                children=[
                                    html.Section(
                                        [
                                            html.Div(
                                                [html.Span("Unique members"), html.Strong(f"{view.unique_member_count:,}", id="metric-unique")],
                                                className="metric-card",
                                            ),
                                            html.Div(
                                                [html.Span("Multi-channel"), html.Strong(f"{view.multi_channel_count:,}", id="metric-multi")],
                                                className="metric-card",
                                            ),
                                            html.Div(
                                                [html.Span("Events applied"), html.Strong(f"{view.event_count:,}", id="metric-events")],
                                                className="metric-card",
                                            ),
                                            html.Div(
                                                [html.Span("Observations"), html.Strong(f"{view.observation_count:,}", id="metric-observations")],
                                                className="metric-card",
                                            ),
                                        ],
                                        className="metric-grid monitor-metric-grid",
                                        **{"aria-label": "Replay totals"},
                                    ),
                                    html.P(
                                        "Sampling revisions and quote outcomes use replay time; "
                                        "collection health below uses wall-clock time.",
                                        className="monitor-context-note",
                                    ),
                                    html.Section(
                                        _channel_cards(html, view),
                                        id="channel-grid",
                                        className="channel-grid monitor-channel-grid",
                                        **{"aria-label": "Sampling channels"},
                                    ),
                                    html.Section(
                                        [
                                            html.Div(
                                                [
                                                    html.Div([
                                                        html.H2("Recorded symbol observations"),
                                                        html.P("Filter or sort the latest channel results at this replay time."),
                                                    ]),
                                                    html.Div(
                                                        f"{len(view.rows):,} rows",
                                                        id="row-count",
                                                        className="row-count",
                                                    ),
                                                ],
                                                className="table-heading",
                                            ),
                                            dag.AgGrid(
                                                id="market-state-grid",
                                                className="ag-theme-quartz-dark market-grid",
                                                rowData=view.grid_records(),
                                                columnDefs=_column_definitions(),
                                                defaultColDef={
                                                    "sortable": True,
                                                    "filter": True,
                                                    "floatingFilter": True,
                                                    "resizable": True,
                                                },
                                                dashGridOptions={
                                                    "animateRows": False,
                                                    "tooltipShowDelay": 350,
                                                    "tooltipHideDelay": 10_000,
                                                    "pagination": True,
                                                    "paginationPageSize": 50,
                                                    "paginationPageSizeSelector": [25, 50, 100, 250],
                                                    "enableCellTextSelection": True,
                                                    "ensureDomOrder": True,
                                                    "getRowId": {"function": "params.data.symbol"},
                                                },
                                                style={"height": "min(52vh, 620px)"},
                                            ),
                                        ],
                                        className="table-panel monitor-table-panel",
                                        **{"aria-label": "Recorded symbol observations"},
                                    ),
                                    *([html.Section(
                                        _acquisition_health_panel(html, acquisition_health_reader()),
                                        id="acquisition-health-panel",
                                        className="acquisition-health-panel",
                                        **{"aria-label": "Acquisition health"},
                                    )] if acquisition_health_reader else []),
                                ],
                            ),
                            dcc.Tab(
                                label="Alerts",
                                value="alerts",
                                className="dashboard-tab",
                                selected_className="dashboard-tab-selected",
                                children=[html.Section(
                                    [html.H2("Alerts"), html.P("No separate historical alert feed is connected. Collection health remains available under Monitor.")],
                                    className="workspace-placeholder",
                                )],
                            ),
                        ],
                    ),
                ],
                id="main-workspace",
                className="main-workspace",
            ),
        ],
        id="dashboard-page",
        className="dashboard-shell theme-dark",
        **{"data-panels-retracted": "false"},
    )

    if historical_sessions is not None:
        @app.callback(
            Output("historical-date-picker","date"),
            Output("historical-date-prev","disabled"),
            Output("historical-date-next","disabled"),
            Output("historical-date-status","children"),
            Output("historical-loaded-date","children"),
            Output("historical-session-key","data"),
            Input("historical-date-picker","date"),
            Input("historical-date-prev","n_clicks"),
            Input("historical-date-next","n_clicks"),
            prevent_initial_call=True,
        )
        def change_historical_date(value,_prev,_next):
            trigger=ctx.triggered_id
            if trigger=="historical-date-prev":
                value=historical_sessions.adjacent(-1)
            elif trigger=="historical-date-next":
                value=historical_sessions.adjacent(1)
            try:
                changed,detail=historical_sessions.switch(value)
            except Exception as error:
                changed=False
                detail=f"Date load unavailable ({type(error).__name__}: {error}); previous session retained."
            day=str(historical_sessions.current.day)
            return (day,historical_sessions.adjacent(-1) is None,
                    historical_sessions.adjacent(1) is None,detail,day,
                    historical_sessions.key if changed else no_update)

    if acquisition_health_reader:
        @app.callback(Output("acquisition-health-panel", "children"),
                      Input("acquisition-health-tick", "n_intervals"),
                      *([Input("historical-session-key","data")] if historical_sessions is not None else []))
        def update_acquisition_health(_ticks: int, *_session) -> list[Any]:
            return _acquisition_health_panel(html, acquisition_health_reader())

    if historical_refresh is not None:
        @app.callback(
            Output("historical-refresh-count", "data"),
            Output("historical-acquisition-status", "children"),
            Input("historical-refresh-tick", "n_intervals"),
        )
        def refresh_historical_evidence(tick):
            try:
                changed, detail = historical_refresh()
                return tick if changed else no_update, detail
            except Exception as error:
                return no_update, ("Historical evidence unavailable ("+type(error).__name__
                    +"); current chart retained. No provider client in viewer.")

    if live_mode:
        @app.callback(
            Output("live-refresh-count", "data"),
            Output("live-data-status", "children"),
            *[Output(f"membership-{tier}-grid", "rowData") for tier in TIERS],
            *[Output(f"membership-{tier}-count", "children") for tier in TIERS],
            Input("live-tail-tick", "n_intervals"),
        )
        def refresh_committed_live(_tick: int) -> tuple[Any, ...]:
            """Refresh status and the exact same projected Membership state.

            They are one Dash response, not a chain of callbacks whose
            intermediate store can lag behind an already advanced journal.
            Ordinary reads and membership publishing remain independent.
            """
            assert live_refresh is not None
            try:
                new_events, detail = live_refresh()
                projected = controller.snapshot()
                records = membership_tier_records(
                    build_quote_dashboard_view(projected.state)
                )
            except Exception as error:
                return (
                    no_update,
                    f"READ-ONLY ATTACHMENT ERROR: {type(error).__name__}: {error}. "
                    "Displayed evidence is not current; no collector was changed.",
                    *((no_update,) * (2 * len(TIERS))),
                )
            return (
                {
                    "event_count": projected.applied_event_count,
                    "refresh": _tick,
                },
                detail,
                *[records[tier] for tier in TIERS],
                *[f"{len(records[tier]):,}" for tier in TIERS],
            )

    if operator_enabled:
        # The client-side binder only emits an untrusted proposed drop to a
        # Dash Store. It cannot mutate a grid, queue a request, or publish.
        app.clientside_callback(
            ClientsideFunction(
                namespace="mbMembershipDrag", function_name="bind"
            ),
            Output("membership-drag-binding-status", "data"),
            Input("workspace-mode", "value"),
            *[Input(f"membership-{tier}-grid", "id") for tier in TIERS],
        )

        @app.callback(
            Output("membership-drag-status", "children"),
            Input("membership-drag-binding-status", "data"),
            Input("membership-drag-diagnostic", "data"),
        )
        def drag_setup_status(
            binding: Mapping[str, Any] | None,
            diagnostic: Mapping[str, Any] | None,
        ) -> str:
            if isinstance(diagnostic, dict):
                phase = diagnostic.get("phase")
                reason = str(diagnostic.get("reason") or "")
                if phase == "drop-missed":
                    return reason or "Drop not registered. Retry."
                if phase == "drop-rejected":
                    return reason or "Drop rejected. Retry."
                if phase == "drop-received":
                    return reason + " · Check Preview below; Confirm is still required."
                if phase == "drag-started":
                    return reason
            if binding and binding.get("ready") is True:
                return (
                    "Drag a symbol by its grip to prepare the Preview automatically. "
                    "Only Confirm queues a Membership request."
                )
            if binding and binding.get("phase") == "drag-unavailable":
                return (
                    "Drag unavailable; choose manual fields for automatic Preview. "
                    + str(binding.get("reason") or "")
                )
            return "Preparing drag handles; manual fields prepare previews automatically."

    if operator_enabled:
        @app.callback(
            Output("operator-symbol", "value"),
            Output("operator-action", "value"),
            Output("operator-target", "value"),
            Output("operator-drag-intent", "data"),
            Input("membership-selected-symbol", "data"),
            Input("membership-drag-request", "data"),
            prevent_initial_call=True,
        )
        def sync_operator_selected_symbol(
            symbol: str | None,
            proposed_drag: Mapping[str, Any] | None,
        ) -> tuple[Any, Any, Any, Any]:
            # Reflect a drop's proposed action in the controls. A preview is
            # produced independently; this reflection NEVER submits anything.
            if (
                "membership-drag-request.data" in ctx.triggered_prop_ids
                and isinstance(proposed_drag, dict)
            ):
                source, target = (
                    proposed_drag.get("source_tier"),
                    proposed_drag.get("destination_tier"),
                )
                tiers = ("uni", "focus", "hot")
                proposed_symbol = proposed_drag.get("symbol")
                if (
                    source in tiers and target in tiers and source != target
                    and isinstance(proposed_symbol, str)
                ):
                    action = (
                        "promote" if tiers.index(target) > tiers.index(source)
                        else "demote"
                    )
                    return (
                        proposed_symbol.strip().upper(), action, target,
                        dict(proposed_drag),
                    )
                return (no_update,) * 4
            # Auto-follow after a published move may select the same symbol.
            # Never change the action/target to an automatic *reverse* action:
            # doing so could re-enable Confirm after the previous request.
            # Operator edits or a new drag are required to choose the next
            # destination. Backend preview will refuse stale directions.
            return (
                symbol if isinstance(symbol, str) and symbol else no_update,
                no_update,
                no_update,
                no_update,
            )

        @app.callback(
            Output("operator-proposal", "data"),
            Output("operator-preview-status", "children"),
            Output("operator-confirm-button", "disabled"),
            Output("operator-command", "data"),
            Output("operator-submit-status", "children"),
            Input("operator-confirm-button", "n_clicks"),
            Input("operator-symbol", "value"),
            Input("operator-action", "value"),
            Input("operator-target", "value"),
            Input("operator-drag-intent", "data"),
            State("operator-proposal", "data"),
            State("operator-csrf", "data"),
            prevent_initial_call=True,
        )
        def handle_operator_request(
            _confirm_clicks: int | None,
            symbol: str | None,
            action: str | None,
            target: str | None,
            proposed_drag: Mapping[str, Any] | None,
            proposal: Mapping[str, Any] | None,
            csrf: str | None,
        ) -> tuple[Any, ...]:
            """Prepare an advisory Preview automatically; only Confirm submits.

            The frontend may update the symbol/action/target together after a
            drop. The drag intent arrives in that SAME update and takes
            precedence over intermediate field echoes. Echoes matching an
            existing preview do not invalidate it. All calls to Confirm still
            check the exact displayed fields and the backend worker gate.
            The last confirmed command and receipt persist separately.
            """
            if csrf != operator_token:
                return (
                    None, "Operator session authorization invalid.", True,
                    no_update, no_update,
                )
            changed = set(ctx.triggered_prop_ids)
            normalized_symbol = str(symbol or "").strip().upper()
            requested_action = str(action or "")
            requested_target = str(target or "")
            requested = (normalized_symbol, requested_action, requested_target)

            if "operator-confirm-button.n_clicks" in changed:
                if not isinstance(proposal, dict) or not proposal.get("proposal_id"):
                    return (
                        None, "No current preview. Select the action again.",
                        True, no_update, no_update,
                    )
                recorded = (
                    proposal.get("symbol"),
                    proposal.get("action"),
                    proposal.get("target"),
                )
                if requested != recorded:
                    return (
                        None, "Request changed since preview. Review the updated action.",
                        True, no_update, no_update,
                    )
                try:
                    result = operator_actions.confirm(proposal["proposal_id"])
                    request = result["request"]
                    command_id = request["id"]
                except (OSError, ValueError, TypeError, KeyError) as error:
                    return (
                        None,
                        "Confirm refused: " + str(error).replace(
                            "Preview again.",
                            "Reselect an action/destination or repeat the drag.",
                        ),
                        True, no_update, no_update,
                    )
                return (
                    None,
                    f"Confirmed {proposal['symbol']}: "
                    f"{proposal['before'].upper()} → {proposal['after'].upper()}. "
                    "The worker request is queued; membership is not yet effective.",
                    True,
                    command_id,
                    f"LAST REQUEST QUEUED · {command_id}. "
                    "Await the existing membership worker's receipt.",
                )

            if "operator-drag-intent.data" in changed:
                if not isinstance(proposed_drag, dict):
                    return (
                        None, "Invalid drag intent. Try dragging again.",
                        True, no_update, no_update,
                    )
                source = proposed_drag.get("source_tier")
                destination = proposed_drag.get("destination_tier")
                dropped_symbol = proposed_drag.get("symbol")
                ranks = ("uni", "focus", "hot")
                if source not in ranks or destination not in ranks or source == destination:
                    return (
                        None, "Drop must be between two different Membership tiers.",
                        True, no_update, no_update,
                    )
                expected = (
                    str(dropped_symbol or "").strip().upper(),
                    "promote" if ranks.index(destination) > ranks.index(source) else "demote",
                    destination,
                )
                if requested != expected:
                    # The UI has not yet reflected the drag intent into all
                    # three controls. NEVER enable Confirm for mismatched
                    # fields; their subsequent change automatically previews.
                    return (
                        None, "Preparing the drop preview; controls are synchronizing.",
                        True, no_update, no_update,
                    )
                try:
                    reviewed = operator_actions.preview_drop(
                        expected[0], source, destination,
                    )
                except (OSError, ValueError, TypeError, KeyError) as error:
                    return (
                        None, f"Drop preview refused: {error}",
                        True, no_update, no_update,
                    )
                status = (
                    f"DRAG PREVIEW ONLY · {reviewed['symbol']}: "
                    f"{reviewed['before'].upper()} → {reviewed['after'].upper()} "
                    f"({reviewed['action']}); based on r{reviewed['based_on_revision']}; "
                    f"expires {reviewed['expires_at_utc']}. "
                    "Review this change, then click Confirm once."
                )
                return reviewed, status, False, no_update, no_update

            if changed & {
                "operator-symbol.value",
                "operator-action.value",
                "operator-target.value",
            }:
                if (
                    isinstance(proposal, dict)
                    and requested == (
                        proposal.get("symbol"),
                        proposal.get("action"),
                        proposal.get("target"),
                    )
                ):
                    # Programmatic field echoes from drag/selection must not
                    # erase the current valid Preview or the last receipt.
                    return (no_update,) * 5
                if not normalized_symbol:
                    return (
                        None, "Enter a symbol to prepare a preview.",
                        True, no_update, no_update,
                    )
                if requested_action not in {"promote", "demote"} or requested_target not in TIERS:
                    return (
                        None, "Choose an action and destination to prepare a preview.",
                        True, no_update, no_update,
                    )
                try:
                    reviewed = operator_actions.preview(
                        normalized_symbol, requested_action, requested_target,
                    )
                except (OSError, ValueError, TypeError, KeyError) as error:
                    return (
                        None, f"Automatic preview unavailable: {error}",
                        True, no_update, no_update,
                    )
                status = (
                    f"AUTOMATIC PREVIEW ONLY · {reviewed['symbol']}: "
                    f"{reviewed['before'].upper()} → {reviewed['after'].upper()} "
                    f"({reviewed['action']}); based on r{reviewed['based_on_revision']}; "
                    f"expires {reviewed['expires_at_utc']}. "
                    "Review this change, then click Confirm once."
                )
                return reviewed, status, False, no_update, no_update

            return (no_update,) * 5

        @app.callback(
            Output("operator-receipt-status", "children"),
            Input("operator-command", "data"),
            Input("operator-receipt-tick", "n_intervals"),
        )
        def update_operator_receipt(command_id: str | None, _tick: int) -> str:
            if not isinstance(command_id, str) or not command_id:
                return "No worker receipt."
            try:
                receipt = operator_actions.result(command_id)
            except (OSError, ValueError, TypeError, KeyError) as error:
                return f"Receipt unavailable: {error}. No additional command was queued."
            status = str(receipt.get("status", "UNAVAILABLE"))
            message = str(receipt.get("message") or receipt.get("note") or "")
            return (
                f"Worker receipt · {command_id}: {status}"
                + (f" · {message}" if message else "")
            )

    if operator_enabled:
        @app.callback(
            Output("operator-follow-request", "data"),
            Output("operator-follow-seen", "data"),
            Input("operator-receipt-tick", "n_intervals"),
            Input("operator-command", "data"),
            Input("rendered-event-count", "data"),
            *[Input(f"membership-{tier}-grid", "rowData") for tier in TIERS],
            State("operator-follow-seen", "data"),
        )
        def follow_confirmed_effective_membership(
            _tick: int, command_id: str | None,
            _rendered: int,
            uni_rows: list[dict[str, Any]] | None,
            focus_rows: list[dict[str, Any]] | None,
            hot_rows: list[dict[str, Any]] | None,
            seen: str | None,
        ) -> tuple[Any, Any]:
            """Follow once only after worker receipt AND effective roster agree.

            A queued request or future-effective publication is never
            interpreted as a completed move; a subsequent different
            membership command may supersede the expected destination.
            """
            unchanged = (no_update, no_update)
            if not command_id or command_id == seen:
                return unchanged
            try:
                receipt = operator_actions.result(command_id)
                if receipt.get("status") != "EFFECTIVE_AS_PUBLISHED":
                    return unchanged
                symbol, tier = receipt.get("symbol"), receipt.get("target")
                if not isinstance(symbol, str) or tier not in TIERS:
                    return unchanged
                view = build_quote_dashboard_view(controller.snapshot().state)
                records = membership_tier_records(view)
                if not any(item.get("symbol") == symbol for item in records[tier]):
                    return unchanged
                displayed = dict(zip(TIERS, (uni_rows, focus_rows, hot_rows)))
                if not any(
                    isinstance(item, dict) and item.get("symbol") == symbol
                    for item in (displayed[tier] or [])
                ):
                    # Ensure browser grid has the destination row before
                    # issuing AG Grid scrollTo, avoiding callback ordering races.
                    return unchanged
            except (OSError, ValueError, TypeError, KeyError):
                return unchanged
            return (
                {"symbol": symbol, "tier": tier, "command_id": command_id},
                command_id,
            )

    if not live_mode:
        @app.callback(
            *[Output(f"membership-{tier}-grid", "rowData") for tier in TIERS],
            *[Output(f"membership-{tier}-count", "children") for tier in TIERS],
            Input("rendered-event-count", "data"),
            *([Input("historical-session-key","data")] if historical_sessions is not None else []),
        )
        def update_membership_lists(_event_count: int,*_session) -> tuple[Any, ...]:
            replay_view = build_quote_dashboard_view(controller.snapshot().state)
            records = membership_tier_records(replay_view)
            return (
                *[records[tier] for tier in TIERS],
                *[f"{len(records[tier]):,}" for tier in TIERS],
            )

    @app.callback(
        Output("find-membership-grid","rowData"),
        Output("find-membership-grid","selectedRows"),
        Output("find-membership-count","children"),
        Input("find-membership-tier","value"),
        *[Input(f"membership-{tier}-grid","rowData") for tier in TIERS],
        Input("membership-selected-symbol","data"),
        State("find-membership-grid","rowData"),
        State("find-membership-grid","selectedRows"),
    )
    def update_find_membership(tier, *args):
        # Reuse the effective-time roster already projected for Membership.
        # Changes in prices alone do not replace the ticker list.
        records = dict(zip(TIERS,args[:len(TIERS)]))
        selected, previous_rows, previous_selection = args[-3:]
        rows = _find_symbol_rows(records.get(tier,[])) if tier in TIERS else []
        selection = {"ids":[selected]} if any(r["symbol"]==selected for r in rows) else []
        return (no_update if rows==previous_rows else rows,
                no_update if rows==previous_rows and selection==previous_selection else selection,
                f"{len(rows):,} symbols")

    @app.callback(
        Output("membership-selected-symbol", "data"),
        *[Output(f"membership-{tier}-grid", "selectedRows") for tier in TIERS],
        Output("membership-search-status", "children"),
        *[Output(f"membership-{tier}-grid", "scrollTo") for tier in TIERS],
        Output("membership-search-symbol", "value"),
        Output("chart-symbol-current", "children"),
        Output("observation-overlay-symbol", "value"),
        Output("observation-overlay-search-status", "children"),
        *[Input(f"membership-{tier}-grid", "cellClicked") for tier in TIERS],
        Input("membership-find-button", "n_clicks"),
        Input("membership-search-symbol", "n_submit"),
        Input("observation-overlay-symbol-apply", "n_clicks"),
        Input("observation-overlay-symbol", "n_submit"),
        *(
            [
                Input("membership-drag-request", "data"),
                Input("operator-follow-request", "data"),
            ] if operator_enabled else []
        ),
        *([Input("historical-session-key","data")] if historical_sessions is not None else []),
        Input("find-membership-grid","cellClicked"),
        State("membership-search-symbol", "value"),
        State("observation-overlay-symbol", "value"),
        prevent_initial_call=True,
    )
    def select_membership_symbol(*args: Any) -> tuple[Any, ...]:
        """Synchronize submitted ticker and result across read-only workspaces.

        An unsuccessful search clears selection/inspector, not the chart data.
        Neither outcome publishes or alters membership.
        """
        has_chart = replay.observation_overlay is not None
        trigger = ctx.triggered_id
        count = len(TIERS)
        clicks = args[:count]
        selection_input_end = count + 4
        proposed_drag = args[selection_input_end] if operator_enabled else None
        follow_request = args[selection_input_end + 1] if operator_enabled else None
        find_click,search_text,find_text = args[-3:]
        no_scroll = (no_update,) * count
        output_count = count * 2 + 6

        if trigger=="historical-session-key":
            snapshot=controller.snapshot()
            symbol=snapshot.observation_overlay.symbol
            records=membership_tier_records(build_quote_dashboard_view(snapshot.state))
            _,tier=_membership_search_tier(records,symbol)
            message=(f"{symbol} selected for {snapshot.state.session_date}."
                     if tier is not None else f"{symbol} retained from this day's earlier membership.")
            return (symbol,*({"ids":[symbol]} if current==tier else [] for current in TIERS),
                    message,*no_scroll,symbol,symbol,symbol,message)

        following = trigger == "operator-follow-request"
        if operator_enabled and trigger in {
            "membership-drag-request", "operator-follow-request"
        }:
            proposed = follow_request if following else proposed_drag
            raw = proposed.get("symbol") if isinstance(proposed, dict) else None
            from_grid = False
            if not raw:
                return (no_update,) * output_count
        elif trigger == "find-membership-grid":
            raw = find_click.get("rowId") if isinstance(find_click,dict) else None
            if raw is None:
                return (no_update,) * output_count
            # Same selection path as typed Find; scroll the primary tier grid.
            from_grid = False
        elif trigger in {"membership-find-button", "membership-search-symbol"}:
            raw = search_text
            from_grid = False
        elif trigger in {
            "observation-overlay-symbol-apply", "observation-overlay-symbol"
        }:
            raw = find_text
            from_grid = False
        else:
            raw = None
            from_grid = False
            for tier, click in zip(TIERS, clicks):
                if trigger == f"membership-{tier}-grid" and isinstance(click, dict):
                    raw = click.get("rowId")
                    from_grid = True
                    break
            if raw is None:
                return (no_update,) * output_count

        attempted = str(raw or "").strip().upper()

        def rejected(message: str) -> tuple[Any, ...]:
            # Clearing the selection also clears the inspector. The previous
            # chart is intentionally left intact until a valid ticker is found.
            chart_symbol = (
                controller.snapshot().observation_overlay.symbol if has_chart
                else None
            )
            return (
                None,
                *([] for _ in TIERS),
                message,
                *no_scroll,
                attempted,
                chart_symbol if chart_symbol else "None loaded",
                attempted,
                message,
            )

        if not attempted or len(attempted) > 20:
            return rejected("Enter a valid ticker (maximum 20 characters).")
        records = membership_tier_records(
            build_quote_dashboard_view(controller.snapshot().state)
        )
        symbol, tier = _membership_search_tier(records, attempted)
        if tier is None:
            if operator_enabled and trigger in {
                "membership-drag-request", "operator-follow-request"
            }:
                return (no_update,) * output_count
            message = f"{symbol} is not a listed member at the current replay time."
            if has_chart:
                message += " The displayed chart is unchanged."
            return rejected(message)
        if operator_enabled and trigger == "membership-drag-request":
            if not isinstance(proposed_drag, dict) or tier != proposed_drag.get("source_tier"):
                return (no_update,) * output_count
        if following and (
            not isinstance(follow_request, dict)
            or tier != follow_request.get("tier")
        ):
            return (no_update,) * output_count

        capture_warning = ""
        if has_chart:
            started = perf_timer.perf_counter()
            try:
                controller.select_overlay_symbol(symbol)
            except (ValueError, RuntimeError) as error:
                return rejected(f"Chart selection unavailable: {error}")
            finally:
                print(
                    f"OVERLAY SYMBOL SELECTION {symbol}: "
                    f"{perf_timer.perf_counter() - started:.3f}s backend",
                    flush=True,
                )
            if live_symbol_selection_sink is not None:
                # Opt-in nonsecret capture intent only. A failure must not
                # undo the user's valid read-only symbol/chart selection.
                try:
                    live_symbol_selection_sink(symbol)
                except Exception as error:
                    capture_warning = (
                        " OHLCV capture selection unavailable "
                        f"({type(error).__name__}); chart selection retained."
                    )

        tier_name = {"uni": "Uni only", "focus": "Focus only", "hot": "Hot"}[tier]
        message = (
            f"{symbol} is now effective in {tier_name}; selected automatically."
            if following else
            f"{symbol} selected in {tier_name}."
        ) + capture_warning
        scroll = tuple(
            {"rowId": symbol, "rowPosition": "middle"}
            if current == tier and not from_grid else no_update
            for current in TIERS
        )
        return (
            symbol,
            *({"ids": [symbol]} if current == tier else [] for current in TIERS),
            message,
            *scroll,
            symbol,
            symbol if has_chart else "None loaded",
            symbol,
            message,
        )

    @app.callback(
        Output("membership-symbol-inspector", "children"),
        Input("membership-selected-symbol", "data"),
        Input("live-refresh-count" if live_mode else "rendered-event-count", "data"),
        *([Input("historical-session-key","data")] if historical_sessions is not None else []),
    )
    def update_membership_inspector(symbol: str | None, _event_count: int,*_session) -> Any:
        current=controller.snapshot()
        if historical_sessions is not None and ctx.triggered_id=="historical-session-key":
            symbol=current.observation_overlay.symbol
        replay_view = build_quote_dashboard_view(current.state)
        return _membership_inspector(
            html, replay_view, symbol, live_mode=live_mode,
            operator_enabled=operator_enabled,
        )

    @app.callback(
        Output("activity-section", "data"),
        *[Input(f"activity-{section}", "n_clicks") for section in ACTIVITY_SECTIONS],
        State("activity-section", "data"),
        prevent_initial_call=True,
    )
    def select_activity(*args: Any) -> str | Any:
        """Toggle the chosen panel without remounting any controls."""
        current = args[-1]
        selected = str(ctx.triggered_id or "").removeprefix("activity-")
        if selected not in ACTIVITY_SECTIONS:
            return no_update
        return ACTIVITY_RETRACTED if selected == current else selected

    @app.callback(
        Output("overlay-sidebar", "style"),
        Output("replay-controls-panel", "style"),
        *[Output(f"sidebar-{section}", "style") for section in SIDEBAR_SECTIONS],
        *[Output(f"activity-{section}", "className") for section in ACTIVITY_SECTIONS],
        *[Output(f"activity-{section}", "aria-expanded") for section in ACTIVITY_SECTIONS],
        Output("dashboard-page", "data-panels-retracted"),
        Output("activity-panel-slot", "aria-hidden"),
        Input("activity-section", "data"),
    )
    def display_activity(selected: str | None) -> tuple[Any, ...]:
        if selected not in (*ACTIVITY_SECTIONS, ACTIVITY_RETRACTED):
            selected = "information"
        visible = {"display": "block"}
        hidden = {"display": "none"}
        retracted = selected == ACTIVITY_RETRACTED
        # Keep the last activity mounted and visible inside the clipping slot
        # during contraction. The slot itself becomes inert immediately.
        return (
            no_update if retracted else (visible if selected in SIDEBAR_SECTIONS else hidden),
            no_update if retracted else ({"display": "grid"} if selected == "replay" else hidden),
            *[no_update if retracted else (visible if selected == section else hidden) for section in SIDEBAR_SECTIONS],
            *[
                "activity-button" + (" activity-button-selected" if selected == section else "")
                for section in ACTIVITY_SECTIONS
            ],
            *["true" if selected == section else "false" for section in ACTIVITY_SECTIONS],
            "true" if retracted else "false",
            "true" if retracted else "false",
        )

    @app.callback(
        Output("information-session-content", "children"),
        Output("information-content", "children"),
        Output("information-copy", "content"),
        Input("information-refresh-tick", "n_intervals"),
        Input("activity-section", "data"),
        Input("chart-symbol-current", "children"),
        *([Input("historical-session-key","data")] if historical_sessions is not None else []),
        prevent_initial_call=True,
    )
    def refresh_information(_ticks: int, selected: str, symbol: str,*_session) -> tuple[Any, Any, Any]:
        if selected != "information" and ctx.triggered_id!="historical-session-key":
            return no_update, no_update, no_update
        if historical_sessions is not None:
            symbol=controller.snapshot().observation_overlay.symbol
        sections = information_sections()
        copy_sections = [(sections[0][0], [("Chart symbol", symbol or "None loaded"), *sections[0][1]]), *sections[1:]]
        return information_rows(sections[0][1]), information_children(sections[1:]), copy_information(copy_sections)

    @app.callback(
        Output("theme-preference", "data"),
        Input("theme-toggle", "n_clicks"),
        State("theme-preference", "data"),
        prevent_initial_call=True,
    )
    def remember_theme(
        _clicks: int,
        current_theme: str | None,
    ) -> str:
        return "dark" if current_theme == "light" else "light"

    @app.callback(
        Output("dashboard-page", "className"),
        Output("theme-toggle", "children"),
        Input("theme-preference", "modified_timestamp"),
        State("theme-preference", "data"),
    )
    def apply_theme(
        _modified_timestamp: int | None,
        stored_theme: str | None,
    ) -> tuple[str, str]:
        theme = "light" if stored_theme == "light" else "dark"
        next_theme = "Dark mode" if theme == "light" else "Light mode"
        return f"dashboard-shell theme-{theme}", next_theme

    if replay.observation_overlay is not None:

        @app.callback(
            Output("indicators-panel", "children"),
            Input(
                "live-refresh-count" if live_mode else "replay-clock",
                "data" if live_mode else "children",
            ),
            Input("membership-selected-symbol", "data"),
            Input("indicator-rolling-seconds", "value"),
            *([Input("historical-session-key","data")] if historical_sessions is not None else []),
            *([Input("historical-refresh-count", "data")] if historical_refresh is not None else []),
        )
        def update_volume_indicators(
            _clock_or_refresh: Any, selected_symbol: str | None, rolling_seconds: int, *_historical,
        ) -> Any:
            overlay = controller.snapshot().observation_overlay
            if (
                overlay is not None
                and set(ctx.triggered_prop_ids) == {"membership-selected-symbol.data"}
                and selected_symbol != overlay.symbol
            ):
                # A rejected search leaves the displayed chart and its
                # indicators on their last successfully selected symbol.
                return no_update
            if type(rolling_seconds) is not int or rolling_seconds not in ROLLING_SECONDS_OPTIONS:
                return no_update
            return indicator_children(overlay, rolling_seconds)

        if with_indicator_plot:
            @app.callback(
                Output("stored-indicator-plot", "figure"),
                Input("live-refresh-count" if live_mode else "replay-clock",
                      "data" if live_mode else "children"),
                Input("membership-selected-symbol", "data"),
                Input("indicator-rolling-seconds", "value"),
                Input("stored-indicator-plot-target", "data"),
                Input("theme-preference", "data"),
                *([Input("historical-session-key","data")] if historical_sessions is not None else []),
                *([Input("historical-refresh-count", "data")] if historical_refresh is not None else []),
            )
            def update_stored_indicator_plot(
                _clock, selected_symbol, rolling_seconds, target, theme, *_historical,
            ):
                from mb_market_data.overlay_stored_indicator_view import build_stored_indicator_figure, LABELS
                if not isinstance(target,str) or target not in LABELS:
                    return no_update
                overlay = controller.snapshot().observation_overlay
                if (overlay is not None
                        and set(ctx.triggered_prop_ids)=={"membership-selected-symbol.data"}
                        and selected_symbol != overlay.symbol):
                    return no_update
                if type(rolling_seconds) is not int or rolling_seconds not in ROLLING_SECONDS_OPTIONS:
                    return no_update
                try:
                    return build_stored_indicator_figure(
                        stored_indicator_catalog,overlay,target,rolling_seconds=rolling_seconds,
                        theme="light" if theme=="light" else "dark",
                    )
                except (OSError,ValueError,sqlite3.DatabaseError) as error:
                    import plotly.graph_objects as go
                    fig = go.Figure()
                    fig.update_layout(template="plotly_white" if theme=="light" else "plotly_dark",
                                      height=360)
                    fig.add_annotation(text="Stored indicator attachment: "+str(error),
                        x=.5,y=.5,xref="paper",yref="paper",showarrow=False)
                    return fig

            @app.callback(
                Output("stored-indicator-definition","children"),
                Output("stored-indicator-rolling-settings","style"),
                Input("stored-indicator-plot-target","data"),
                Input("indicator-rolling-seconds","value"),
            )
            def update_stored_indicator_definition(target,rolling_seconds):
                from mb_market_data.overlay_stored_indicator_view import (
                    DEFINITIONS, stored_definition_children, rolling_settings_style,
                )
                if (not isinstance(target,str) or target not in DEFINITIONS
                        or type(rolling_seconds) is not int
                        or rolling_seconds not in ROLLING_SECONDS_OPTIONS):
                    return no_update,no_update
                return (stored_definition_children(html,stored_indicator_catalog,target,rolling_seconds),
                        rolling_settings_style(target))

        @app.callback(
            Output("observation-overlay-reference", "data"),
            Output("observation-overlay-reference-mode", "data"),
            Output("observation-overlay-set-reference", "children"),
            Input("observation-overlay-set-reference", "n_clicks"),
            Input("observation-overlay-reset-reference", "n_clicks"),
            Input("observation-overlay-chart", "clickData"),
            Input("membership-selected-symbol", "data"),
            *([Input("historical-session-key","data")] if historical_sessions is not None else []),
            State("observation-overlay-reference-mode", "data"),
            State("observation-overlay-chart", "figure"),
            State("observation-overlay-candle-field", "value"),
            prevent_initial_call=True,
        )
        def select_overlay_reference(
            _set_clicks: int | None,
            _reset_clicks: int | None,
            click_data: Mapping[str, Any] | None,
            _selected_symbol: str | None,
            *session_and_state: Any,
        ) -> tuple[Any, bool, str]:
            choosing,figure_data,candle_field=session_and_state[-3:]
            trigger = ctx.triggered_id
            if trigger=="historical-session-key":
                return None,False,"Set 0% reference"
            if trigger == "membership-selected-symbol":
                current_overlay = controller.snapshot().observation_overlay
                if (
                    current_overlay is None
                    or _selected_symbol != current_overlay.symbol
                ):
                    return no_update, no_update, no_update
                return None, False, "Set 0% reference"
            if trigger == "observation-overlay-reset-reference":
                return None, False, "Set 0% reference"
            if trigger == "observation-overlay-set-reference":
                return no_update, True, "Click a candle or quote…"
            if trigger != "observation-overlay-chart" or not choosing:
                return no_update, bool(choosing), no_update
            overlay = controller.snapshot().observation_overlay
            if overlay is None:
                return no_update, True, "Click a candle or quote…"
            selected = selected_reference_from_click(
                overlay, click_data, figure_data, candle_field
            )
            if selected is None:
                return no_update, True, "Choose a candle or quote price"
            return selected, False, "Set 0% reference"

        @app.callback(
            Output("observation-overlay-band", "children"),
            Output("observation-overlay-band", "style"),
            Output("observation-overlay-as-of", "children"),
            Output("observation-overlay-evidence", "children"),
            Output("observation-overlay-chart", "figure"),
            Output("observation-overlay-chart", "className"),
            Output("observation-overlay-reference-label", "children"),
            Output("observation-overlay-viewport", "data"),
            Output("observation-overlay-title", "children"),
            Output("observation-overlay-description", "children"),
            Input(
                "live-refresh-count" if live_mode else "replay-clock",
                "data" if live_mode else "children",
            ),
            Input("theme-preference", "modified_timestamp"),
            Input("observation-overlay-uni-size", "value"),
            Input("observation-overlay-uni-opacity", "value"),
            Input("observation-overlay-focus-size", "value"),
            Input("observation-overlay-focus-opacity", "value"),
            Input("observation-overlay-hot-size", "value"),
            Input("observation-overlay-hot-opacity", "value"),
            Input("observation-overlay-detailed-hover", "value"),
            Input("observation-overlay-shift-hover", "data"),
            Input("observation-overlay-units", "value"),
            Input("observation-overlay-reference", "data"),
            Input("observation-overlay-chart", "relayoutData"),
            Input("membership-selected-symbol", "data"),
            *([Input("historical-session-key","data")] if historical_sessions is not None else []),
            *([Input("historical-refresh-count", "data")] if historical_refresh is not None else []),
            State("theme-preference", "data"),
            State("observation-overlay-viewport", "data"),
        )
        def update_observation_overlay(
            _replay_clock: str,
            _theme_modified: int | None,
            uni_size: str | None,
            uni_opacity: float | None,
            focus_size: str | None,
            focus_opacity: float | None,
            hot_size: str | None,
            hot_opacity: float | None,
            detailed_hover_value: list[str] | None,
            shift_hover: bool | None,
            units: str | None,
            selected_reference: Mapping[str, Any] | None,
            relayout_data: Mapping[str, Any] | None,
            _selected_symbol: str | None,
            *refresh_and_state: Any,
        ) -> tuple[Any, ...]:
            stored_theme, stored_viewport = refresh_and_state[-2:]
            overlay = controller.snapshot().observation_overlay
            if overlay is None:
                return (no_update,) * 10
            if (
                set(ctx.triggered_prop_ids) == {"membership-selected-symbol.data"}
                and _selected_symbol != overlay.symbol
            ):
                # A rejected ticker clears Membership details but must not
                # redraw or otherwise change the previously selected chart.
                return (no_update,) * 10
            overlay_view = build_observation_overlay_view(overlay)
            theme = "light" if stored_theme == "light" else "dark"
            triggered = ctx.triggered_prop_ids
            viewport = resolve_overlay_time_viewport(
                overlay,
                stored_viewport,
                relayout_data
                if "observation-overlay-chart.relayoutData" in triggered
                else None,
                off_hours=False,
            )
            figure = build_observation_overlay_figure(
                overlay,
                theme=theme,
                point_styles={
                    "uni": _overlay_point_style(uni_size, uni_opacity),
                    "focus": _overlay_point_style(focus_size, focus_opacity),
                    "hot": _overlay_point_style(hot_size, hot_opacity),
                },
                off_hours=False,
                units=units if units in {"price", "percent"} else "price",
                selected_reference=selected_reference,
                detailed_hover=(
                    isinstance(detailed_hover_value, list)
                    and "show" in detailed_hover_value
                ),
                shift_hover=shift_hover is True,
                relayout_data={
                    key: value
                    for key, value in (relayout_data or {}).items()
                    if key.startswith("yaxis") and "historical-session-key.data" not in triggered
                    and (historical_sessions is None or not isinstance(stored_viewport,Mapping)
                         or stored_viewport.get("session_date")==str(overlay.session_date))
                },
                viewport=viewport,
            )
            reference = resolve_reference(overlay, selected_reference)
            reference_label = (
                f"0%: ${reference[0]:g} · {reference[1]}"
                if reference is not None
                else (
                    ("Percent unavailable; showing Price. " if units == "percent" else "")
                    + "0% reference waits for an eligible regular-session candle or quote open. "
                    "Use Set 0% reference to choose a visible price."
                )
            )
            return (
                overlay_view.current_band_label,
                {
                    "borderColor": overlay_view.current_band_color,
                    "color": overlay_view.current_band_color,
                },
                overlay_view.replay_time_et_text,
                overlay_view.evidence_text,
                figure,
                "overlay-chart",
                reference_label,
                viewport,
                f"Observation Overlay · {overlay_view.symbol}",
                _overlay_description(overlay, live_mode=live_mode),
            )

    if request_server_stop is not None:

        @app.callback(
            Output("server-stop-confirm", "displayed"),
            Input("server-stop", "n_clicks"),
            prevent_initial_call=True,
        )
        def confirm_server_stop(_clicks: int) -> bool:
            return True

        @app.callback(
            Output("server-stop-status", "children"),
            Input("server-stop-confirm", "submit_n_clicks"),
            prevent_initial_call=True,
        )
        def stop_server(_submit_clicks: int) -> str:
            timer = Timer(0.2, request_server_stop)
            timer.daemon = True
            timer.start()
            return "Stopping…"

    @app.callback(
        Output("replay-toggle", "children"),
        Output("replay-toggle", "disabled"),
        Output("replay-step", "disabled"),
        Output("replay-tick", "disabled"),
        Output("replay-status", "children"),
        Output("replay-status", "className"),
        Output("replay-clock", "children"),
        Output("replay-progress-label", "children"),
        Output("replay-progress-fill", "style"),
        Output("state-as-of", "children"),
        Output("metric-unique", "children"),
        Output("metric-multi", "children"),
        Output("metric-events", "children"),
        Output("metric-observations", "children"),
        Output("row-count", "children"),
        Output("channel-grid", "children"),
        Output("market-state-grid", "rowData"),
        Output("rendered-event-count", "data"),
        Input("replay-toggle", "n_clicks"),
        Input("replay-step", "n_clicks"),
        Input("replay-restart", "n_clicks"),
        Input("replay-seek", "n_clicks"),
        Input("replay-tick", "n_intervals"),
        Input("replay-speed", "value"),
        *([Input("live-refresh-count", "data")] if live_mode else []),
        *([Input("historical-session-key","data")] if historical_sessions is not None else []),
        State("rendered-event-count", "data"),
        State("replay-seek-time", "value"),
    )
    def update_replay(
        _toggle_clicks: int | None,
        _step_clicks: int | None,
        _restart_clicks: int | None,
        _seek_clicks: int | None,
        _ticks: int,
        speed: float,
        *tail_and_state: Any,
    ) -> tuple[Any, ...]:
        rendered_event_count,seek_time=tail_and_state[-2:]
        trigger = ctx.triggered_id
        if live_mode:
            updated = controller.snapshot()
        else:
            selected_speed = float(speed)
            if controller.snapshot().speed != selected_speed:
                controller.set_speed(selected_speed)

        seek_error: str | None = None
        if live_mode:
            pass  # The live projector is advanced only by committed tail events.
        elif trigger == "replay-toggle":
            updated = controller.toggle()
        elif trigger == "replay-step":
            updated = controller.step()
        elif trigger == "replay-restart":
            updated = controller.restart()
        elif trigger == "replay-seek":
            current = controller.snapshot()
            session_date = current.state.session_date
            try:
                if session_date is None:
                    raise ValueError("This replay has no session date.")
                target_utc = _parse_seek_time_utc(
                    session_date,
                    seek_time,
                )
                updated = controller.seek(target_utc)
            except ValueError as exc:
                seek_error = str(exc)
                updated = controller.snapshot()
        elif trigger == "replay-speed":
            updated = controller.snapshot()
        elif trigger == "replay-tick":
            updated = controller.tick()
        else:
            updated = controller.snapshot()

        control_values: tuple[Any, ...] = _control_values(updated, live_mode=live_mode)
        if seek_error is not None:
            error_values = list(control_values)
            error_values[4] = seek_error
            error_values[5] = "replay-status status-error"
            control_values = tuple(error_values)
        state_changed = (trigger=="historical-session-key" or
                         updated.applied_event_count != rendered_event_count)
        if state_changed:
            updated_view = build_quote_dashboard_view(updated.state)
            state_values: tuple[Any, ...] = (
                f"State as of {updated_view.as_of_et_text}",
                f"{updated_view.unique_member_count:,}",
                f"{updated_view.multi_channel_count:,}",
                f"{updated_view.event_count:,}",
                f"{updated_view.observation_count:,}",
                f"{len(updated_view.rows):,} rows",
                _channel_cards(html, updated_view),
                updated_view.grid_records(),
                updated.applied_event_count,
            )
        else:
            state_values = (no_update,) * 9

        return (*control_values, *state_values)

    return app
