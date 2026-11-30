"""Presentation of the first composed volume indicators; no acquisition or state."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from mb_market_data.overlay_indicators import VolumeIndicatorSnapshot


ET = ZoneInfo("America/New_York")
STATUS_LABELS = {
    "ready": "Ready",
    "partial": "Partial data",
    "waiting": "Waiting",
    "unavailable": "Not ready",
}


def _time_text(value: datetime | None) -> str:
    return value.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET") if value else "Unavailable"


def _value_text(
    value: int | float | None, *, percent: bool = False, multiple: bool = False,
) -> str:
    if value is None:
        return "—"
    if percent:
        if 0 < value < 0.0001:
            return "<0.0001%"
        return f"{value:,.4f}".rstrip("0").rstrip(".") + "%"
    if multiple:
        return "<0.01×" if 0 < value < 0.01 else f"{value:,.2f}×"
    if isinstance(value, float) and value.is_integer():
        return f"{int(value):,}"
    return f"{value:,}"


def _result_card(
    html: Any, *, key: str, title: str, description: str, formula: str,
    result: Any, percent: bool = False, multiple: bool = False,
) -> Any:
    return html.Article(
        [
            html.Div(
                [
                    html.H3(title),
                    html.Span(
                        STATUS_LABELS.get(result.status, result.status),
                        id=f"indicator-{key}-status",
                        className=f"indicator-status indicator-status-{result.status}",
                    ),
                ],
                className="indicator-card-heading",
            ),
            html.P(description, className="indicator-description"),
            html.Div(
                [
                    html.Strong(
                        _value_text(result.value, percent=percent, multiple=multiple),
                        id=f"indicator-{key}-value",
                    ),
                    html.Span(
                        "the same-time median" if multiple else
                        "of shares outstanding" if percent else "shares"
                    ),
                ],
                className="indicator-value",
            ),
            html.P(
                "Volume through " + _time_text(result.through_utc)
                if result.through_utc else "Volume boundary unavailable",
                id=f"indicator-{key}-through",
                className="indicator-through",
            ),
            html.P(result.reason, id=f"indicator-{key}-reason", className="indicator-reason"),
            html.P(formula, className="indicator-formula"),
        ],
        className="indicator-card",
        **{"aria-label": title, "data-status": result.status},
    )


def volume_indicator_children(
    html: Any, snapshot: VolumeIndicatorSnapshot | None, *, live_mode: bool = False,
) -> list[Any]:
    """Render one coherent selected-symbol result generation."""
    if snapshot is None:
        return [
            html.H2("Indicators"),
            html.P(
                "No chart data is loaded for this session. Open a session with a "
                "selected chart symbol to inspect regular-session volume and share turnover.",
                className="indicator-empty",
            ),
        ]

    policy_text = (
        "Live · received completed bars"
        if live_mode else "Historical · completed-bar availability model"
    )
    coverage = (
        f"{snapshot.regular_bar_count:,} of {snapshot.expected_bar_count:,} "
        "completed five-minute intervals returned"
    )
    if snapshot.omitted_interval_count:
        coverage += (f" · {snapshot.omitted_interval_count:,} omitted within acquired range "
                     "(no reported volume)")
    if snapshot.stale_tail:
        coverage += " · latest expected interval not yet available"
    if snapshot.volume.value is None and snapshot.missing_intervals:
        coverage += " · no established cumulative total"
    shares = _value_text(snapshot.shares_outstanding)
    source = snapshot.source_id or "No matching OHLCV source"
    baseline = snapshot.baseline
    point = snapshot.baseline_point
    matched_time = (
        f"{point.through_minute // 60:02d}:{point.through_minute % 60:02d} ET"
        if point is not None else "the volume boundary"
    )
    baseline_coverage = (
        f"{point.contributing_sessions} of {point.expected_sessions} prior sessions "
        f"support the boundary {matched_time}"
        if point is not None else
        "No matching time boundary is available in prepared history."
        if baseline is not None else
        "No usable prepared history for this symbol and session."
    )
    if point is not None and point.omitted_intervals is not None:
        baseline_coverage += (f" · {point.reported_intervals:,} returned and "
                              f"{point.omitted_intervals:,} omitted intervals across contributing sessions")
    median = (
        f"{_value_text(point.median_volume)} shares · through {matched_time}"
        if point is not None and point.median_volume is not None else "Unavailable"
    )
    history_details = []
    if baseline is not None:
        history_details = [
            ("History target session", str(baseline.target_session)),
            ("History provider", baseline.provider),
            ("History volume basis", baseline.volume_basis),
            ("History definition", f"v{baseline.definition_version}"),
            ("History prepared", _time_text(baseline.prepared_at_utc)),
            ("History fingerprint", baseline.source_fingerprint),
            ("History request", baseline.request_key),
            ("History sources", "; ".join(baseline.source_ids)),
        ]
    if point is not None:
        history_details.extend([
            ("Incomplete prior sessions", ", ".join(map(str, point.missing_sessions)) or "None"),
            ("Prior sessions already closed at this time", ", ".join(map(str, point.short_sessions)) or "None"),
        ])
    details = [
        ("Coverage", html.Span(coverage, id="indicator-coverage")),
        ("Shares outstanding", html.Span(shares, id="indicator-shares-outstanding")),
        ("Shares observed", html.Span(_time_text(snapshot.shares_observed_at_utc), id="indicator-shares-observed")),
        ("OHLCV received", html.Span(_time_text(snapshot.source_received_at_utc), id="indicator-source-received")),
        ("Same-time median volume", html.Span(median, id="indicator-history-median")),
        ("Historical coverage", html.Span(baseline_coverage, id="indicator-history-coverage")),
    ]
    return [
        html.Div(
            [
                html.Div([
                    html.H2(f"Indicators · {snapshot.symbol}", id="indicator-title"),
                    html.P("Regular-session activity for the displayed chart symbol."),
                ]),
                html.Span(policy_text, id="indicator-mode", className="indicator-mode"),
            ],
            className="indicator-heading",
        ),
        html.P(
            "Evaluated " + _time_text(snapshot.cutoff_utc),
            id="indicator-evaluated-at",
            className="indicator-evaluation",
        ),
        html.Div(
            [
                _result_card(
                    html, key="volume", title="Regular-session volume",
                    description="Completed 5-minute bars",
                    formula="Completed-bar total − completed preopen volume",
                    result=snapshot.volume,
                ),
                _result_card(
                    html, key="turnover", title="Regular-session share turnover",
                    description="Uses the regular-session volume shown alongside",
                    formula="100 × regular-session volume / shares outstanding",
                    result=snapshot.turnover, percent=True,
                ),
                _result_card(
                    html, key="relative-volume", title="Relative regular-session volume",
                    description="Compared with the same time of day across 30 prior sessions",
                    formula="Regular-session volume ÷ median cumulative volume at the same time",
                    result=snapshot.relative_volume, multiple=True,
                ),
            ],
            className="indicator-cards",
        ),
        html.Dl(
            [html.Div([html.Dt(label), html.Dd(value)]) for label, value in details],
            className="indicator-inputs",
        ),
        html.P(
            "Volume advances through the supported completed-interval boundary. "
            "Omitted intervals within acquired nonempty Schwab sessions contribute no reported volume; "
            "entirely empty sessions remain unknown. Partial values stop at the acquired boundary. "
            "Shares outstanding is the "
            "turnover denominator; this percentage does not measure distinct owners or the freely traded float. "
            "Relative volume compares cumulative totals through the same clock time. "
            "A historical shortened session stops accumulating at its actual close.",
            className="indicator-explanation",
        ),
        html.Details(
            [
                html.Summary("Source and timing details"),
                html.P(
                    "Live calculations use received, completed OHLCV and available quote inputs."
                    if live_mode else
                    "Historical calculations admit each bar at its completion boundary, "
                    "limited by the saved request and receipt. A cache obtained later can supply "
                    "that historical bar; this does not "
                    "reconstruct when MasterBot originally received it. Later-downloaded provider "
                    "history may also include revisions that were not known during the replayed session."
                ),
                html.Dl([
                    html.Div([html.Dt("Completed-bar total"), html.Dd(_value_text(snapshot.total_completed_bar_volume))]),
                    html.Div([html.Dt("Completed preopen volume"), html.Dd(_value_text(snapshot.preopen_completed_bar_volume))]),
                    html.Div([html.Dt("OHLCV source"), html.Dd(source)]),
                    html.Div([html.Dt("Shares observation"), html.Dd(snapshot.shares_acquisition_id or "Unavailable")]),
                    html.Div([html.Dt("Availability rule"), html.Dd(snapshot.availability_policy)]),
                    html.Div([html.Dt("Definitions"), html.Dd(
                        f"{snapshot.volume.definition_id} v{snapshot.volume.definition_version}; "
                        f"{snapshot.turnover.definition_id} v{snapshot.turnover.definition_version}; "
                        f"{snapshot.relative_volume.definition_id} v{snapshot.relative_volume.definition_version}"
                    )]),
                    *[html.Div([html.Dt(label), html.Dd(value)]) for label, value in history_details],
                ]),
            ],
            className="indicator-source-details",
        ),
    ]
