"""Shared indicator workspace; plot only attached, exact stored publications."""
from __future__ import annotations

from html import escape
from textwrap import wrap

from .indicator_core import INDICATOR_DEFINITIONS, QUOTE_COUNTER_VOLUME, QUOTE_COUNTER_TURNOVER
from .observation_overlay_view import overlay_hoverlabel
from .quote_volume_indicators import ROLLING_SECONDS_OPTIONS

from .incremental_quote_engine import (
    NORMALIZED_TARGET, RAW_TARGET, VOLUME_TARGETS, PRICE_TARGETS,
    REGULAR_VOLUME_TARGET,
)
from .observation_overlay import ET

LABELS = dict(zip(
    (NORMALIZED_TARGET, *VOLUME_TARGETS, *PRICE_TARGETS, RAW_TARGET),
    ("#1 Short-term normalized volume (exp.)",
     "#2 Overnight share turnover",
     "#3 Regular-session volume",
     "#4 Regular-session share turnover",
     "#5 Relative regular-session volume",
     "#6 Range (exp.)", "#7 pRange (exp.)", "#8 nRange (exp.)",
     "#1 raw Rolling quote-counter increase"),
))
AUX_VOLUME = QUOTE_COUNTER_VOLUME.definition_id
AUX_TURNOVER = QUOTE_COUNTER_TURNOVER.definition_id
LABELS.update({
    AUX_VOLUME: "#3a Quote volume since reference (exp.)",
    AUX_TURNOVER: "#4a Quote turnover since reference (exp.)",
})
ROW_TARGETS = dict(zip(
    ("1","2","3","4","5","6","7","8","3a","4a","1-raw"),
    (NORMALIZED_TARGET,*VOLUME_TARGETS,*PRICE_TARGETS,AUX_VOLUME,AUX_TURNOVER,RAW_TARGET),
))

# Display metadata only: no indicator arithmetic or storage definitions change.
# Keep the parameter descriptions faithful to the versioned calculation contract.
DEFINITIONS = {
    NORMALIZED_TARGET: (
        "I₁(t) = 100 × ΔQₙ(t) / M₃₀  [%]",
        "Recent reported quote-counter increase divided by the median full regular-session candle volume. Displayed as a percent; the stored result is a fraction.",
        (("Historical lookback","30 trading sessions"),("Volume basis","Experimental mixed quote/candle basis")),
    ),
    VOLUME_TARGETS[0]: (
        "I₂ = 100 × Vₒ / S  [%]",
        "Vₒ is reported completed preopen candle volume (midnight ET to the regular open); S is shares outstanding.",
        (("Candle interval","5 minutes"),("Typical update","Finalized at the regular open, once inputs are known")),
    ),
    VOLUME_TARGETS[1]: (
        "I₃(t) = Vᵣ(t)  [shares]",
        "Cumulative reported volume in completed regular-session candles through the supported time t. Equivalent to completed total minus completed preopen volume when both are known.",
        (("Candle interval","5 minutes"),("Window","Regular session")),
    ),
    VOLUME_TARGETS[2]: (
        "I₄(t) = 100 × Vᵣ(t) / S  [%]",
        "Regular-session cumulative volume (#3) divided by the visible positive shares-outstanding reference S.",
        (("Candle interval","5 minutes"),),
    ),
    VOLUME_TARGETS[3]: (
        "I₅(t) = Vᵣ(t) / M₃₀(t)  [multiple]",
        "Regular-session cumulative volume divided by the historical median cumulative volume at the same supported time of day. A missing or zero median is unavailable.",
        (("Historical lookback","30 trading sessions"),("Candle interval","5 minutes"),("Coverage","30 contributing sessions required")),
    ),
    PRICE_TARGETS[0]: (
        "Range = 100 × (H − L) / O  [%]",
        "Total excursion using one coherent eligible quote's open O, high H and low L. The regular-session scope of the provider fields is experimental.",
        (("Source","Recorded real-time quote"),),
    ),
    PRICE_TARGETS[1]: (
        "pRange = 100 × (H / O − 1)  [%]",
        "Upward excursion relative to the quote-reported open O, using the same coherent open/high/low reference as Range.",
        (("Source","Recorded real-time quote"),),
    ),
    PRICE_TARGETS[2]: (
        "nRange = 100 × (1 − L / O)  [%]",
        "Downward excursion relative to the quote-reported open O, using the same coherent open/high/low reference as Range.",
        (("Source","Recorded real-time quote"),),
    ),
    AUX_VOLUME: (
        "I₃ₐ(t) = Q(t) − Q(ref)  [shares]",
        "Difference between compatible visible quote volume counters. The reference may be provisional opening evidence or the first recorded valid quote; this is not candle volume.",
        (("Source","Recorded quote.totalVolume"),),
    ),
    AUX_TURNOVER: (
        "I₄ₐ(t) = 100 × I₃ₐ(t) / S  [%]",
        "Quote-counter volume since the selected reference, divided by the visible positive shares-outstanding reference S.",
        (("Source","Quote-counter delta; experimental"),),
    ),
    RAW_TARGET: (
        "ΔQₙ(t) = Q(latest) − Q(ref)  [shares]",
        "Counter increase between recorded receipts. The reference is selected for the requested rolling window N, or an expanding window when earlier observations are absent. No extrapolation.",
        (("Source","Recorded quote.totalVolume"),),
    ),
}


def _et_x(value):
    # Plotly date axes use explicit ET wall-clock coordinates. The original
    # aware timestamps remain in hover metadata, independent of browser zone.
    return value.astimezone(ET).replace(tzinfo=None).isoformat()


def _stamp(value):
    return (value.astimezone(ET).strftime("%H:%M:%S.%f").rstrip("0").rstrip(".")+" ET"
            if value is not None else "—")


def _plot_value(result):
    value = result.value
    if value is None:
        return None
    return 100 * value if result.unit == "fraction" else value


def _axis_unit(target):
    if target in (RAW_TARGET, REGULAR_VOLUME_TARGET, AUX_VOLUME):
        return "Shares", ""
    if target == VOLUME_TARGETS[-1]:
        return "Multiple", "×"
    return "Percent", "%"


def default_plot_target(catalog):
    if catalog is None or not catalog.targets:
        return REGULAR_VOLUME_TARGET
    return REGULAR_VOLUME_TARGET if REGULAR_VOLUME_TARGET in catalog.targets else catalog.targets[0]


def build_stored_indicator_figure(catalog, overlay, target, *, rolling_seconds=60, theme="dark"):
    """One selected series, causal prefix, and explicit held candle values.

    A held-value endpoint or gap edge is display-only, not a new publication.
    Quote series use observed samples only; no invented sample at the cursor.
    """
    import plotly.graph_objects as go

    if theme not in ("dark","light"):
        raise ValueError("Invalid indicator plot theme")
    axis_title,suffix = _axis_unit(target)
    title = LABELS.get(target,"Stored indicator")
    identity = f"{overlay.session_date}:{overlay.symbol}:{target}" if overlay is not None else "none"
    if target in (NORMALIZED_TARGET,RAW_TARGET):
        identity += f":N{rolling_seconds}"
    fig = go.Figure()
    fig.update_layout(
        template="plotly_white" if theme=="light" else "plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",plot_bgcolor="rgba(0,0,0,0)",
        height=360,margin=dict(l=70,r=24,t=42,b=45),showlegend=False,
        title=dict(text=title,x=0.02,font=dict(size=15)),
        hovermode="closest",hoverlabel=overlay_hoverlabel(theme),uirevision=identity,
        xaxis=dict(type="date",title="Eastern Time",tickformat="%H:%M",
                   hoverformat="%H:%M:%S ET",gridcolor="rgba(127,150,170,0.18)"),
        yaxis=dict(title=axis_title,ticksuffix=suffix,gridcolor="rgba(127,150,170,0.18)"),
    )

    def empty(reason):
        fig.add_annotation(text=reason,x=.5,y=.5,xref="paper",yref="paper",
                           showarrow=False,font=dict(size=13))
        return fig

    if overlay is None:
        return empty("No selected chart symbol.")
    if catalog is None:
        # The table can calculate a current value, but it is not a stored series.
        fig.update_xaxes(showticklabels=False)
        fig.update_yaxes(showticklabels=False)
        return empty("No indicator series attached.")
    if overlay.session_date != catalog.day:
        return empty("No attached stored generation for this trading date.")
    opening,closing = catalog.bounds
    fig.update_xaxes(range=[_et_x(opening),_et_x(closing)])
    cutoff = min(overlay.replay_time_utc,closing)
    if cutoff < opening:
        return empty("Regular session has not opened.")
    fig.add_vline(x=_et_x(cutoff),line_width=1,line_dash="dot",
                  line_color="#8596a5",opacity=.7)
    if target not in catalog.targets:
        return empty("No attached generation for this indicator.")
    window = catalog.window(symbol=overlay.symbol,session_date=overlay.session_date,
                            target=target,start=opening,end=cutoff,
                            rolling_seconds=rolling_seconds)
    if not window.points and window.predecessor is None:
        return empty(window.reason or "No stored publication at or before the replay time.")
    candle = window.source_kind=="candle"
    x,y,metadata,sizes,colors = [],[],[],[],[]
    color = "#147b75" if theme=="light" else "#56c8ba"
    partial_color = "#a76611" if theme=="light" else "#e9b763"

    def add(at,point,*,held=False):
        r = point.result
        x.append(_et_x(at))
        y.append(_plot_value(r))
        metadata.append([
            "Held value (display only)" if held else "Stored publication",
            _stamp(point.evaluated_at_utc),_stamp(r.through_utc),
            r.status,point.tier,"<br>".join(escape(line) for line in wrap(r.reason,width=66)),
        ])
        sizes.append(0 if held else (5 if candle else 3))
        colors.append(partial_color if r.status=="partial" else color)

    previous = window.predecessor
    if candle and previous is not None and previous.result.value is not None:
        add(opening,previous,held=True)
    for point in window.points:
        # End the preceding held segment at an explicit unavailable transition,
        # then emit a NULL at the same instant to break the step curve.
        if (candle and previous is not None and previous.result.value is not None
                and point.result.value is None
                and point.evaluated_at_utc>previous.evaluated_at_utc):
            add(point.evaluated_at_utc,previous,held=True)
        add(point.evaluated_at_utc,point)
        previous = point
    if (candle and previous is not None and previous.result.value is not None
            and previous.evaluated_at_utc<cutoff):
        add(cutoff,previous,held=True)
    if not any(v is not None for v in y):
        latest = window.latest
        reason = latest.result.reason if latest is not None else window.reason
        return empty("No numeric stored value through this cursor. "+reason)
    trace_class = go.Scatter if candle else go.Scattergl
    options = dict(
        x=x,y=y,customdata=metadata,mode="lines+markers" if candle else "markers",
        name=title,connectgaps=False,marker=dict(size=sizes,color=colors),
        hovertemplate="%{x|%H:%M:%S} ET<br>Value: %{y:.8g}"+suffix+
            "<br>%{customdata[0]}<br>Published: %{customdata[1]}<br>Data through: %{customdata[2]}"+
            "<br>Quality: %{customdata[3]} · %{customdata[4]}<br>%{customdata[5]}<extra></extra>",
    )
    if candle:
        options["line"]=dict(shape="hv",color=color,width=2)
    fig.add_trace(trace_class(**options))
    return fig


def stored_definition_children(html,catalog,target,rolling_seconds):
    equation,description,parameters = DEFINITIONS[target]
    definition = INDICATOR_DEFINITIONS[target]
    rows = list(parameters)
    if target in (NORMALIZED_TARGET,RAW_TARGET):
        rows.append(("Selected rolling window",f"{rolling_seconds} seconds"))
        stored_seconds = catalog.rolling_seconds if catalog is not None else None
        if stored_seconds is not None:
            rows.append(("Stored rolling window",f"{stored_seconds} seconds"))
    note = ""
    if catalog is None:
        note = "No indicator series attached. The calculated table remains available."
    elif target not in catalog.targets:
        note = "No stored generation for this indicator. The calculated table remains available."
    elif target in (NORMALIZED_TARGET,RAW_TARGET) and catalog.rolling_seconds != rolling_seconds:
        note = ("The mixed-provider table and plot both require the stored rolling window; "
                "other windows have not been generated." if getattr(catalog,"has_massive_inputs",False) is True
                else "The stored plot requires the stored rolling window. Changing the setting updates the calculated table, not the saved series.")
    return html.Div([
        html.H3(LABELS[target],id="stored-indicator-definition-title"),
        html.P(equation,id="stored-indicator-equation",className="stored-indicator-equation"),
        html.P(description,className="indicator-description"),
        html.Dl([
            html.Div([html.Dt(label),html.Dd(value)])
            for label,value in rows+[("Definition version",str(definition.version))]
        ],className="indicator-inputs"),
        html.P(note,id="stored-indicator-definition-note",className="indicator-summary-note")
        if note else None,
    ],**{"data-selected-indicator":target})


def rolling_settings_style(target):
    return {"display":"block"} if target in (NORMALIZED_TARGET,RAW_TARGET) else {"display":"none"}


def stored_plot_panel(html,dcc,catalog,overlay,*,rolling_seconds=60,live_mode=False):
    target = default_plot_target(catalog)
    explanation = (
        "Select an indicator in the table. Real Time series are not attached."
        if live_mode else
        "Select an indicator in the table. Historical publications through the replay cursor."
        if catalog is not None else
        "Select an indicator in the table. No Historical series attached."
    )
    return html.Section([
        html.H2("Indicator plot"),
        html.P(explanation,className="indicator-explanation"),
        dcc.Graph(id="stored-indicator-plot",
                  figure=build_stored_indicator_figure(catalog,overlay,target,
                                                     rolling_seconds=rolling_seconds),
                  config={"displaylogo":False,"responsive":True,"scrollZoom":True}),
        html.Div([
            html.H2("Indicator definition and settings"),
            html.Div(stored_definition_children(html,catalog,target,rolling_seconds),
                     id="stored-indicator-definition"),
            # Keep the setting mounted when hidden, preserving the selected
            # window as the operator switches among indicator rows.
            html.Div([
                html.Label("Rolling window (seconds)",htmlFor="indicator-rolling-seconds"),
                dcc.RadioItems(
                    id="indicator-rolling-seconds",
                    options=[{"label":str(n),"value":n} for n in ROLLING_SECONDS_OPTIONS],
                    value=rolling_seconds,inline=True,
                    labelStyle={"marginRight":"1rem"},
                ),
            ],id="stored-indicator-rolling-settings",style=rolling_settings_style(target),
              className="stored-indicator-settings"),
        ],className="stored-indicator-definition-panel"),
    ],id="stored-indicator-plot-panel",className="indicator-panel")
