"""Plot exact stored Historical indicator publications, not recomputed values."""
from __future__ import annotations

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
    if target in (RAW_TARGET, REGULAR_VOLUME_TARGET):
        return "Shares", ""
    if target == VOLUME_TARGETS[-1]:
        return "Multiple", "×"
    return "Percent", "%"


def default_plot_target(catalog):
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
        hovermode="closest",uirevision=identity,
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
            r.status,point.tier,r.reason,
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


def stored_plot_panel(html,dcc,catalog,overlay,*,rolling_seconds=60):
    target = default_plot_target(catalog)
    return html.Section([
        html.H2("Stored indicator plot"),
        html.P("Historical · saved publications through the replay cursor. "
               "Candles: stepped held values; quote indicators: observed samples. "
               "Unavailable values are gaps.",className="indicator-explanation"),
        html.Label("Indicator",htmlFor="stored-indicator-plot-target"),
        dcc.RadioItems(
            id="stored-indicator-plot-target",
            options=[{"label":LABELS[t],"value":t} for t in catalog.targets],
            value=target,inline=True,
            className="stored-indicator-plot-selector",
        ),
        dcc.Graph(id="stored-indicator-plot",
                  figure=build_stored_indicator_figure(catalog,overlay,target,
                                                     rolling_seconds=rolling_seconds),
                  config={"displaylogo":False,"responsive":True,"scrollZoom":True}),
    ],id="stored-indicator-plot-panel",className="indicator-panel")
