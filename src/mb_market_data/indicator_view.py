"""Compact and detailed selected-symbol indicator presentation; no acquisition or state."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from mb_market_data.indicator_core import IndicatorResult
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


def _result_value_text(result: IndicatorResult | None, *, percent=False, multiple=False) -> str:
    if result is None:
        return "—"
    value = result.value
    if percent and result.unit == "fraction" and value is not None:
        value *= 100
    return _value_text(value, percent=percent, multiple=multiple)


def _result_card(
    html: Any, *, key: str, title: str, description: str, formula: str,
    result: Any, percent: bool = False, multiple: bool = False,
    through_label: str = "Volume through ", unit_label: str | None = None,
    missing_through_label: str = "Volume boundary unavailable",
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
                        _result_value_text(result, percent=percent, multiple=multiple),
                        id=f"indicator-{key}-value",
                    ),
                    html.Span(
                        unit_label if unit_label is not None else
                        "the same-time median" if multiple else
                        "of shares outstanding" if percent else "shares"
                    ),
                ],
                className="indicator-value",
            ),
            html.P(
                through_label + _time_text(result.through_utc)
                if result.through_utc else missing_through_label,
                id=f"indicator-{key}-through",
                className="indicator-through",
            ),
            html.P(result.reason, id=f"indicator-{key}-reason", className="indicator-reason"),
            html.P(formula, className="indicator-formula"),
        ],
        className="indicator-card",
        **{"aria-label": title, "data-status": result.status},
    )


def _quote_receipt(value):
    if value is None:
        return "Unavailable"
    return value.astimezone(ET).isoformat(timespec="milliseconds")


def _overnight_children(html, snapshot):
    overnight = snapshot.overnight
    if overnight is None:
        return []
    coverage = (
        f"{overnight.returned_intervals} returned / {overnight.supported_intervals} supported / "
        f"{overnight.expected_intervals} expected five-minute intervals"
        if overnight.expected_intervals is not None else "Unavailable"
    )
    omitted = (str(overnight.omitted_intervals) if overnight.omitted_intervals is not None
               else "Unknown")
    return [
        html.H2("Overnight activity"),
        _result_card(
            html, key="overnight-turnover", title="#2 · Overnight share turnover",
            description="Reported completed candles from midnight ET to regular-session opening",
            formula="100 × overnight reported candle volume / shares outstanding",
            result=overnight.turnover, percent=True,
        ),
        html.Dl([
            html.Div([html.Dt("Overnight reported volume"),
                      html.Dd(_value_text(overnight.volume.value), id="indicator-overnight-volume-value")]),
            html.Div([html.Dt("Premarket coverage"),
                      html.Dd(coverage, id="indicator-overnight-coverage")]),
        ], className="indicator-inputs"),
        html.Details([
            html.Summary("Overnight volume source and timing details"),
            html.P(overnight.volume.reason, id="indicator-overnight-volume-reason"),
            html.Dl([
                html.Div([html.Dt("Window start"), html.Dd(_time_text(overnight.window_start_utc))]),
                html.Div([html.Dt("Window end"), html.Dd(_time_text(overnight.window_end_utc))]),
                html.Div([html.Dt("Supported through"), html.Dd(_time_text(overnight.supported_through_utc))]),
                html.Div([html.Dt("Omitted intervals"), html.Dd(omitted)]),
                html.Div([html.Dt("Zero inferred from regular-session evidence"),
                          html.Dd("Yes — zero reported volume" if overnight.zero_from_regular_evidence else "No")]),
                html.Div([html.Dt("Shares outstanding"), html.Dd(_value_text(snapshot.shares_outstanding))]),
                html.Div([html.Dt("Shares observation"), html.Dd(snapshot.shares_acquisition_id or "Unavailable")]),
                html.Div([html.Dt("Shares observed"), html.Dd(_time_text(snapshot.shares_observed_at_utc))]),
                html.Div([html.Dt("OHLCV received"), html.Dd(_time_text(snapshot.source_received_at_utc))]),
                html.Div([html.Dt("OHLCV source"), html.Dd(snapshot.source_id or "Unavailable")]),
                html.Div([html.Dt("Availability rule"), html.Dd(snapshot.availability_policy)]),
                html.Div([html.Dt("Definitions"), html.Dd(
                    f"{overnight.volume.definition_id} v{overnight.volume.definition_version}; "
                    f"{overnight.turnover.definition_id} v{overnight.turnover.definition_version}")]),
            ]),
        ], className="indicator-source-details"),
    ]


def _price_range_children(html, snapshot):
    prices = snapshot.price_ranges
    if prices is None:
        return []
    ref = prices.reference

    def card(key, title, description, formula, result):
        return _result_card(
            html, key=key, title=title, description=description, formula=formula,
            result=result, percent=True, unit_label="of opening price",
            through_label="Quote received ", missing_through_label="Quote receipt unavailable",
        )

    details = [
        ("Price basis", "Schwab quote.openPrice/highPrice/lowPrice — experimental"),
        ("Opening price", _value_text(ref.open_price) if ref else "Unavailable"),
        ("Session high (provider reported)", _value_text(ref.high_price) if ref else "Unavailable"),
        ("Session low (provider reported)", _value_text(ref.low_price) if ref else "Unavailable"),
        ("Reference receipt", _quote_receipt(ref.received_at_utc) if ref else "Unavailable"),
        ("Acquisition available", _quote_receipt(ref.available_at_utc) if ref else "Unavailable"),
        ("Provider quote time", _quote_receipt(ref.quote_time_utc) if ref else "Unavailable"),
        ("Regular-market trade time", _quote_receipt(ref.regular_trade_time_utc) if ref else "Unavailable"),
        ("Reference acquisition", f"{ref.channel}: {ref.acquisition_id}" if ref else "Unavailable"),
        ("Reference age at session boundary",
         f"{prices.age_seconds:.3f} seconds" if prices.age_seconds is not None else "Unavailable"),
        ("Freshness allowance", f"{ref.freshness_seconds} seconds" if ref else "Unavailable"),
        ("Definitions", "; ".join(f"{r.definition_id} v{r.definition_version}"
                                  for r in (prices.range, prices.p_range, prices.n_range))),
    ]
    return [
        html.H2("Price range indicators (experimental)"),
        html.P(
            "One coherent real-time quote price reference. Provider regular-session scope "
            "is not yet independently verified. No historical volume reference or current "
            "five-minute candle is required.", className="indicator-explanation",
        ),
        html.Div([
            card("range", "#6 · Range", "Total price excursion", "100 × (high − low) / open; pRange + nRange", prices.range),
            card("p-range", "#7 · pRange", "Maximum upward excursion", "100 × (high − open) / open", prices.p_range),
            card("n-range", "#8 · nRange", "Maximum downward excursion (positive magnitude)", "100 × (open − low) / open", prices.n_range),
        ], className="indicator-cards"),
        html.Details([
            html.Summary("Price range source and timing details"),
            html.Dl([html.Div([html.Dt(label), html.Dd(value)]) for label, value in details]),
        ], className="indicator-source-details"),
    ]


def _rolling_quote_children(html, snapshot):
    rolling = snapshot.quote_counter.rolling if snapshot.quote_counter else None
    if rolling is None:
        return []
    ref, latest = rolling.reference, rolling.latest
    mode_label = {
        "none": "No sampled window",
        "rolling": "Full rolling window",
        "opening_provisional": "Opening expansion (provisional opening quote)",
        "first_observation_expanding": "First-observation expansion (partial coverage)",
    }[rolling.window_mode]

    def duration(value):
        return f"{value:.3f} seconds" if value is not None else "Unavailable"

    return [
        html.H2("Indicator #1 · short-term normalized volume"),
        html.P(
            "Experimental mixed-basis approximation: no compatible quote-counter daily median "
            "has been established. This version explicitly uses the full regular-session "
            "five-minute candle median for normalization; measurement bases differ.",
            id="indicator-rolling-normalization", className="indicator-explanation",
        ),
        *([_result_card(
            html, key="rolling-quote-daily-ratio", title="Short-term normalized volume (experimental)",
            description=f"Mixed basis · N = {rolling.requested_seconds} seconds · {mode_label}",
            formula="100 × rolling quote-counter increase / median full-day candle volume",
            result=snapshot.rolling_daily_ratio, percent=True,
            unit_label="of median daily candle volume", through_label="Quote received ",
        )] if snapshot.rolling_daily_ratio is not None else []),
        _result_card(
            html, key="rolling-quote-volume", title="Rolling quote-counter increase",
            description=f"N = {rolling.requested_seconds} seconds · {mode_label}",
            formula="Latest quote.totalVolume − selected recorded reference counter (no extrapolation)",
            result=rolling.volume, through_label="Quote received ",
        ),
        html.Dl([
            html.Div([html.Dt("Historical daily candle median"),
                      html.Dd(_value_text(snapshot.rolling_daily_point.median_volume)
                              if snapshot.rolling_daily_point is not None
                              and snapshot.rolling_daily_point.median_volume is not None
                              else "Unavailable", id="indicator-rolling-daily-median")]),
            html.Div([html.Dt("Full-day historical coverage"),
                      html.Dd(f"{snapshot.rolling_daily_point.contributing_sessions} of 30 sessions"
                              if snapshot.rolling_daily_point is not None else "Unavailable")]),
            html.Div([html.Dt("Window mode"), html.Dd(mode_label, id="indicator-rolling-window-mode")]),
            html.Div([html.Dt("Ideal window start (clamped to opening)"), html.Dd(_quote_receipt(rolling.target_start_utc))]),
            html.Div([html.Dt("Actual reference receipt"), html.Dd(_quote_receipt(ref.received_at_utc) if ref else "Unavailable")]),
            html.Div([html.Dt("Reference counter"), html.Dd(_value_text(ref.value) if ref else "Unavailable")]),
            html.Div([html.Dt("Latest receipt"), html.Dd(_quote_receipt(latest.received_at_utc) if latest else "Unavailable")]),
            html.Div([html.Dt("Latest counter"), html.Dd(_value_text(latest.value) if latest else "Unavailable")]),
            html.Div([html.Dt("Actual sampled span"), html.Dd(duration(rolling.actual_seconds), id="indicator-rolling-actual-span")]),
            html.Div([html.Dt("Start offset (ideal − actual; negative = later reference)"), html.Dd(duration(rolling.start_lag_seconds))]),
            html.Div([html.Dt("Rolling definition"), html.Dd(f"{rolling.volume.definition_id} v{rolling.volume.definition_version}")]),
            html.Div([html.Dt("Latest receipt age at session evaluation boundary"), html.Dd(duration(rolling.latest_age_seconds))]),
            html.Div([html.Dt("Valid observations in sampled window"), html.Dd(str(rolling.sample_count))]),
            html.Div([html.Dt("Reference acquisition"), html.Dd(f"{ref.channel}: {ref.acquisition_id}" if ref else "Unavailable")]),
            html.Div([html.Dt("Latest acquisition"), html.Dd(f"{latest.channel}: {latest.acquisition_id}" if latest else "Unavailable")]),
        ], className="indicator-inputs"),
    ]


def _quote_counter_children(html, snapshot):
    counter = snapshot.quote_counter
    if counter is None:
        return []
    ref, latest = counter.reference, counter.latest
    kind = {
        "provisional_opening": "Provisional opening quote",
        "first_observation": "First recorded quote (not full-session volume)",
        "none": "No valid reference",
    }[counter.reference_kind]
    return [
        html.H2("Experimental quote-counter indicators"),
        html.P("Separate from the completed-candle indicators above. These are quote-counter "
               "changes, not a verified regular-session candle volume. Relative volume remains "
               "on the candle basis.", className="indicator-explanation"),
        html.Div([
            _result_card(
                html, key="quote-counter-volume", title="Quote volume since reference",
                description=kind, formula="Latest quote.totalVolume − reference quote.totalVolume",
                result=counter.volume, through_label="Quote received ",
            ),
            _result_card(
                html, key="quote-counter-turnover", title="Quote share turnover since reference",
                description=kind, formula="100 × quote-counter increase / shares outstanding",
                result=counter.turnover, percent=True, through_label="Quote received ",
            ),
        ], className="indicator-cards indicator-quote-cards"),
        html.Dl([
            html.Div([html.Dt("Reference kind"), html.Dd(kind, id="indicator-quote-reference-kind")]),
            html.Div([html.Dt("Reference receipt"), html.Dd(_quote_receipt(ref.received_at_utc) if ref else "Unavailable",
                                                           id="indicator-quote-reference-received")]),
            html.Div([html.Dt("Reference counter"), html.Dd(_value_text(ref.value) if ref else "Unavailable",
                                                           id="indicator-quote-reference-value")]),
            html.Div([html.Dt("Latest quote receipt"), html.Dd(_quote_receipt(latest.received_at_utc) if latest else "Unavailable",
                                                              id="indicator-quote-latest-received")]),
            html.Div([html.Dt("Latest counter"), html.Dd(_value_text(latest.value) if latest else "Unavailable",
                                                        id="indicator-quote-latest-value")]),
            html.Div([html.Dt("Valid counter observations"), html.Dd(f"{counter.sample_count:,}; {counter.decrease_count:,} decreases")]),
        ], className="indicator-inputs"),
        html.Details([
            html.Summary("Quote-counter source details"),
            html.Dl([
                html.Div([html.Dt("Reference acquisition"), html.Dd(f"{ref.channel}: {ref.acquisition_id}" if ref else "Unavailable")]),
                html.Div([html.Dt("Reference provider quote time"), html.Dd(_quote_receipt(ref.quote_time_utc) if ref else "Unavailable")]),
                html.Div([html.Dt("Reference provider trade time"), html.Dd(_quote_receipt(ref.trade_time_utc) if ref else "Unavailable")]),
                html.Div([html.Dt("Reference regular trade time"), html.Dd(_quote_receipt(ref.regular_trade_time_utc) if ref else "Unavailable")]),
                html.Div([html.Dt("Latest acquisition"), html.Dd(f"{latest.channel}: {latest.acquisition_id}" if latest else "Unavailable")]),
                html.Div([html.Dt("Latest acquisition visible"), html.Dd(_quote_receipt(latest.available_at_utc) if latest else "Unavailable")]),
                html.Div([html.Dt("Latest provider trade time"), html.Dd(_quote_receipt(latest.trade_time_utc) if latest else "Unavailable")]),
                html.Div([html.Dt("Shares outstanding reference"), html.Dd(_value_text(snapshot.shares_outstanding) + " · " + _time_text(snapshot.shares_observed_at_utc))]),
                html.Div([html.Dt("Definitions"), html.Dd(
                    f"{counter.volume.definition_id} v{counter.volume.definition_version}; "
                    f"{counter.turnover.definition_id} v{counter.turnover.definition_version}"
                )]),
            ]),
        ], className="indicator-source-details"),
    ]


def _summary_rows(snapshot):
    """Ordered eight objectives, then separately labeled auxiliary calculations."""
    overnight, prices, counter = snapshot.overnight, snapshot.price_ranges, snapshot.quote_counter
    rolling = counter.rolling if counter is not None else None
    return (
        ("1", "Short-term normalized volume", snapshot.rolling_daily_ratio, True, False, True),
        ("2", "Overnight share turnover", overnight.turnover if overnight else None, True, False, False),
        ("3", "Regular-session volume", snapshot.volume, False, False, False),
        ("4", "Regular-session share turnover", snapshot.turnover, True, False, False),
        ("5", "Relative regular-session volume", snapshot.relative_volume, False, True, False),
        ("6", "Range", prices.range if prices else None, True, False, True),
        ("7", "pRange", prices.p_range if prices else None, True, False, True),
        ("8", "nRange", prices.n_range if prices else None, True, False, True),
        ("3a", "Quote volume since reference", counter.volume if counter else None, False, False, True),
        ("4a", "Quote turnover since reference", counter.turnover if counter else None, True, False, True),
        ("1-raw", "Rolling quote-counter increase", rolling.volume if rolling else None, False, False, True),
    )


def _snapshot_text(snapshot, rows, *, live_mode):
    """Portable evidence from the same immutable result generation as the table."""
    def fmt(result, percent=False, multiple=False):
        return _result_value_text(result, percent=percent, multiple=multiple)

    def val(value):
        return "unknown" if value is None else _value_text(value)

    def time(value):
        return _quote_receipt(value)

    lines = [
        f"INDICATOR SNAPSHOT | {snapshot.symbol} | {snapshot.session_date} | "
        + ("Real Time" if live_mode else "Historical"),
        f"Evaluated ET: {time(snapshot.cutoff_utc)}",
        "Data boundary = completed candle through-time or actual quote receipt (ET).",
        "Experimental: #1 mixed quote/candle basis; #6-8 provider price scope provisional.",
        "ID | Indicator | Value | Status | Data boundary ET",
    ]
    for key, title, result, percent, multiple, experimental in rows:
        status = STATUS_LABELS.get(result.status, result.status) if result else "Not ready"
        rendered = fmt(result, percent, multiple)
        if result and result.unit == "shares" and result.value is not None:
            rendered += " shares"
        boundary = time(result.through_utc if result else None)
        lines.append(f"{key} | {title} | {rendered} | {status} | {boundary}")
        if result and result.status != "ready":
            lines.append(f"  {key}: {result.reason}")
    lines.append(
        f"Shares outstanding: {val(snapshot.shares_outstanding)}; observed {time(snapshot.shares_observed_at_utc)}"
    )
    lines.append(
        f"Regular candles: {snapshot.regular_bar_count}/{snapshot.expected_bar_count} returned; "
        f"{snapshot.omitted_interval_count} omitted inside acquired range; stale tail={snapshot.stale_tail}; "
        f"OHLCV received {time(snapshot.source_received_at_utc)}"
    )
    point = snapshot.baseline_point
    lines.append(
        f"Same-time median: {val(point.median_volume if point else None)}; "
        + (f"{point.contributing_sessions}/{point.expected_sessions} prior sessions"
           if point else "history unavailable")
    )
    overnight = snapshot.overnight
    if overnight:
        lines.append(
            f"Overnight volume: {val(overnight.volume.value)}; "
            f"{overnight.returned_intervals}/{overnight.supported_intervals}/{val(overnight.expected_intervals)} "
            "returned/supported/expected; "
            f"omitted={val(overnight.omitted_intervals)}; through {time(overnight.supported_through_utc)}"
        )
    counter = snapshot.quote_counter
    if counter:
        def sample(sample):
            return f"{val(sample.value)} @ {time(sample.received_at_utc)} ({sample.channel})" if sample else "Unavailable"
        lines.append(
            f"Session counter: {counter.reference_kind}; reference {sample(counter.reference)}; "
            f"latest {sample(counter.latest)}; {counter.sample_count} observations; {counter.decrease_count} decreases"
        )
        rolling = counter.rolling
        if rolling:
            point = snapshot.rolling_daily_point
            lines.append(
                f"Rolling N={rolling.requested_seconds}s; mode={rolling.window_mode}; "
                f"actual={rolling.actual_seconds}s; samples={rolling.sample_count}; "
                f"reference {sample(rolling.reference)}; latest {sample(rolling.latest)}"
            )
            lines.append(
                f"Daily candle median: {val(point.median_volume if point else None)}; "
                + (f"{point.contributing_sessions}/{point.expected_sessions} prior sessions"
                   if point else "history unavailable")
            )
    ref = snapshot.price_ranges.reference if snapshot.price_ranges else None
    if ref:
        lines.append(
            f"Provider quote open/high/low: {val(ref.open_price)}/{val(ref.high_price)}/{val(ref.low_price)}; "
            f"receipt {time(ref.received_at_utc)}"
        )
    return "\n".join(lines)


def _compact_summary(html, snapshot, *, live_mode, selectable=False, rows=None, clipboard_text=None, note=None):
    from dash import dcc

    rows = _summary_rows(snapshot) if rows is None else rows
    if selectable:
        from .overlay_stored_indicator_view import ROW_TARGETS

    def table_row(row):
        key, title, result, percent, multiple, experimental = row
        status = result.status if result is not None else "unavailable"
        reason = result.reason if result is not None else "No result is available."
        through = result.through_utc if result is not None else None
        value = _result_value_text(result, percent=percent, multiple=multiple)
        if result and result.unit == "shares" and result.value is not None:
            value += " shares"
        label = title + (" (exp.)" if experimental else "")
        target = ROW_TARGETS.get(key) if selectable else None
        row_props = ({"className":"indicator-selectable-row","data-indicator-target":target}
                     if target is not None else {})
        name = (html.Button(label,type="button",className="indicator-row-select",
                            title="Select this indicator for the plot",
                            **{"aria-pressed":"false"})
                if target is not None else label)
        return html.Tr([
            html.Td(key),
            html.Td(name),
            html.Td(value, id=f"indicator-summary-{key}-value", className="indicator-summary-number"),
            html.Td(html.Span(STATUS_LABELS.get(status, status),
                              id=f"indicator-summary-{key}-status",
                              className=f"indicator-summary-status indicator-summary-status-{status}",
                              title=reason)),
            html.Td(through.astimezone(ET).strftime("%H:%M:%S") if through else "—",
                    id=f"indicator-summary-{key}-through", className="indicator-summary-boundary",
                    title=_quote_receipt(through)),
        ],**row_props)

    def table(data, table_id):
        return html.Table([
            html.Thead(html.Tr([html.Th(t, scope="col") for t in
                               ("#", "Indicator", "Value", "Status", "Data time ET")])),
            html.Tbody([table_row(row) for row in data]),
        ], className="indicator-summary-table", id=table_id)

    return html.Div([
        html.Div([
            html.H3("Indicator values"),
            html.Div([
                html.Span("Copy snapshot"),
                dcc.Clipboard(id="indicator-copy-snapshot",
                              content=(_snapshot_text(snapshot, rows, live_mode=live_mode)
                                       if clipboard_text is None else clipboard_text),
                              title="Copy this evaluated indicator snapshot as text",
                              className="indicator-copy-control"),
            ], className="indicator-copy-action"),
        ], className="indicator-summary-heading"),
        html.Div(table(rows[:8], "indicator-summary-table"), className="indicator-summary-scroll"),
        html.P(note or ("Data time is completed-bar boundary or quote receipt. Exp. = experimental basis; "
               "hover status for its reason."), className="indicator-summary-note"),
        html.Details([
            html.Summary("Auxiliary quote-counter values (#1 raw, #3a, #4a)"),
            html.Div(table(rows[8:], "indicator-auxiliary-summary-table"),
                     className="indicator-summary-scroll"),
        ], className="indicator-summary-auxiliary", id="indicator-auxiliary-summary"),
    ], id="indicator-compact-summary", className="indicator-compact-summary")


def volume_indicator_children(
    html: Any, snapshot: VolumeIndicatorSnapshot | None, *, live_mode: bool = False,
    selectable: bool = False,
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
    heading = [
        html.Div(
            [
                html.Div([
                    html.H2(f"Indicators · {snapshot.symbol}", id="indicator-title"),
                    html.P("Overnight and regular-session activity for the displayed chart symbol."),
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
    ]
    detail_children = [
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
        *_quote_counter_children(html, snapshot),
        *_rolling_quote_children(html, snapshot),
        *_price_range_children(html, snapshot),
        *_overnight_children(html, snapshot),
    ]
    return [
        *heading,
        _compact_summary(html, snapshot, live_mode=live_mode, selectable=selectable),
        html.Details([
            html.Summary("Detailed calculations and source evidence"),
            html.Div(detail_children, className="indicator-full-details-body"),
        ], id="indicator-full-details", className="indicator-full-details"),
    ]



def mixed_indicator_children(html, overlay, quote_snapshot, catalog, *, rolling_seconds):
    """One authoritative as-of publication for the table and stored plot.

    #3a/#4a remain independent, explicitly auxiliary quote-only calculations.
    The legacy Schwab candle calculation/details never supply mixed rows.
    """
    import json
    from .overlay_stored_indicator_view import ROW_TARGETS
    from .indicator_core import INDICATOR_DEFINITIONS
    identity = catalog.massive_inputs_for(overlay.symbol, overlay.session_date)
    if identity is None:
        raise ValueError("No matching mixed indicator identity")
    cursor = min(overlay.replay_time_utc, catalog.bounds[1])
    rows, details, text = [], [], [
        f"INDICATOR SNAPSHOT | {overlay.symbol} | {overlay.session_date} | Historical stored evidence",
        f"Replay cursor ET: {_quote_receipt(overlay.replay_time_utc)}",
        "Schwab quotes / Massive OHLCV and 30-session reference; retrospective completed-bar model.",
        f"Candle source: {identity['candle_source_id']}",
        f"Actual OHLCV receipt UTC: {identity['candle_received_at_utc']}",
        f"History fingerprint: {identity['baseline']['source_fingerprint']}",
        f"History prepared UTC: {identity['baseline']['prepared_at_utc']}",
        f"Rolling window: selected {rolling_seconds}s; stored {catalog.rolling_seconds}s",
        "ID | Indicator | Value | Status | Data boundary ET",
    ]
    for key,title,calculated,percent,multiple,experimental in _summary_rows(quote_snapshot):
        if key in ("3a","4a"):
            result = calculated
        else:
            target = ROW_TARGETS[key]
            window = catalog.as_of(symbol=overlay.symbol,session_date=overlay.session_date,
                                   target=target,at=cursor,rolling_seconds=rolling_seconds)
            point = window.latest
            if point is None:
                definition = INDICATOR_DEFINITIONS[target]
                result = IndicatorResult(target,definition.version,None,definition.unit,
                         "unavailable",window.reason or "No stored publication at this cursor.",
                         None,definition.dependencies)
            else:
                result = point.result
                provenance = getattr(point,"provenance",None)
                details.append(html.Details([
                    html.Summary(f"#{key} {title} · {_result_value_text(result,percent=percent,multiple=multiple)}"),
                    html.P(result.reason),
                    html.P("Published ET: "+_quote_receipt(point.evaluated_at_utc)
                           +" · Data through ET: "+_quote_receipt(result.through_utc)),
                    html.P("Source publication: "+point.event_id),
                    html.Pre(json.dumps(provenance,indent=2,ensure_ascii=False),
                             style={"whiteSpace":"pre-wrap","overflowWrap":"anywhere"})
                    if provenance is not None else None,
                ],className="indicator-source-details"))
        rows.append((key,title,result,percent,multiple,experimental))
        status = STATUS_LABELS.get(result.status,result.status) if result else "Not ready"
        text.append(f"{key} | {title} | {_result_value_text(result,percent=percent,multiple=multiple)} | "
                    f"{status} | {_quote_receipt(result.through_utc if result else None)}")
        if result is not None:
            text.append("  "+result.reason)
    baseline=identity["baseline"]
    return [
        html.Div([html.Div([html.H2(f"Indicators · {overlay.symbol}",id="indicator-title"),
                           html.P("Schwab quotes · Massive OHLCV and historical reference")]),
                  html.Span("Historical · stored publications",id="indicator-mode",className="indicator-mode")],
                 className="indicator-heading"),
        html.P("Evaluated "+_time_text(overlay.replay_time_utc),id="indicator-evaluated-at",
               className="indicator-evaluation"),
        _compact_summary(html,quote_snapshot,live_mode=False,selectable=True,rows=tuple(rows),
                         clipboard_text="\n".join(text),
                         note="Primary indicators and #1 raw use the same stored series as the plots. "
                              "#3a/#4a are independent Schwab quote calculations. "
                              "Data time is completed-bar boundary or quote receipt."),
        html.Details([html.Summary("Detailed calculations and source evidence"),
            html.P("Retrospective evidence, not reconstructed original live availability. "
                   "No Schwab candle fallback for these stored indicators."),
            html.Dl([html.Div([html.Dt(label),html.Dd(value)]) for label,value in (
                ("OHLCV source",identity["candle_source_id"]),
                ("Actual OHLCV receipt UTC",identity["candle_received_at_utc"]),
                ("Historical provider",baseline["provider"]),
                ("Historical reference fingerprint",baseline["source_fingerprint"]),
                ("Historical reference prepared UTC",baseline["prepared_at_utc"]),
                ("Historical full-day median shares",
                 _value_text(baseline["points"][-1]["median_volume"]) if
                 catalog.bounds[1].astimezone(ET).strftime("%H:%M")=="16:00" else "Unavailable on shortened target"),
                ("Stored rolling window",f"{catalog.rolling_seconds} seconds"),
            )],className="indicator-inputs"),
            *details,
            *_quote_counter_children(html,quote_snapshot),
        ],id="indicator-full-details",className="indicator-full-details"),
    ]
