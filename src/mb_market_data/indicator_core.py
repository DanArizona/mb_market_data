"""Small, pure, versioned calculations for the first volume indicators.

The caller supplies normalized values, their quality, and their time boundary.
This module has no provider, persistence, UI, scheduling, or wall-clock access.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from types import MappingProxyType
from typing import Mapping

from .reported_volume import MICROSHARES_PER_SHARE, publish_microshares, valid_reported_shares


@dataclass(frozen=True, slots=True)
class IndicatorDefinition:
    definition_id: str
    version: int
    name: str
    unit: str
    dependencies: tuple[str, ...]
    update_rule: str


REGULAR_SESSION_VOLUME = IndicatorDefinition(
    "regular_session_volume", 2,
    "Regular-session volume — completed 5-minute bars", "shares", (),
    "Completed-bar dataset, session bounds, or evaluation cutoff changes",
)
REGULAR_SESSION_TURNOVER = IndicatorDefinition(
    "regular_session_turnover_percent", 2,
    "Regular-session share turnover", "percent",
    (REGULAR_SESSION_VOLUME.definition_id,),
    "Regular-session volume or visible shares-outstanding reference changes",
)
RELATIVE_REGULAR_SESSION_VOLUME = IndicatorDefinition(
    "relative_regular_session_volume", 2,
    "Relative regular-session volume", "multiple",
    (REGULAR_SESSION_VOLUME.definition_id,),
    "Regular-session volume or its matching historical cumulative-volume baseline changes",
)
QUOTE_COUNTER_VOLUME = IndicatorDefinition(
    "quote_counter_volume_since_reference", 1,
    "Quote-counter volume since reference", "shares", (),
    "Visible real-time Schwab quote counter or reference changes",
)
QUOTE_COUNTER_TURNOVER = IndicatorDefinition(
    "quote_counter_turnover_since_reference", 1,
    "Quote-counter share turnover since reference", "percent",
    (QUOTE_COUNTER_VOLUME.definition_id,),
    "Quote-counter volume or visible shares-outstanding reference changes",
)
ROLLING_QUOTE_COUNTER_VOLUME = IndicatorDefinition(
    "rolling_quote_counter_volume", 2,
    "Rolling or expanding quote-counter increase (unnormalized)", "shares", (),
    "Visible real-time quote counter, evaluation cutoff or requested window changes",
)
ROLLING_QUOTE_DAILY_CANDLE_RATIO = IndicatorDefinition(
    "rolling_quote_volume_relative_daily_candles", 2,
    "Rolling quote volume / historical daily candle volume (mixed-basis experimental)",
    "fraction", (ROLLING_QUOTE_COUNTER_VOLUME.definition_id,),
    "Rolling quote-counter result or prepared daily candle median changes",
)
SESSION_POSITIVE_RANGE = IndicatorDefinition(
    "session_positive_price_range_percent", 1,
    "pRange — upward price excursion", "percent", (),
    "Coherent eligible quote opening/high/low price reference or its quality changes",
)
SESSION_NEGATIVE_RANGE = IndicatorDefinition(
    "session_negative_price_range_percent", 1,
    "nRange — downward price excursion", "percent", (),
    "Coherent eligible quote opening/high/low price reference or its quality changes",
)
SESSION_PRICE_RANGE = IndicatorDefinition(
    "session_price_range_percent", 1,
    "Range — total price excursion", "percent",
    (SESSION_POSITIVE_RANGE.definition_id, SESSION_NEGATIVE_RANGE.definition_id),
    "pRange or nRange result or its quality changes",
)
OVERNIGHT_REPORTED_VOLUME = IndicatorDefinition(
    "overnight_reported_candle_volume", 1,
    "Overnight reported volume — midnight to regular open", "shares", (),
    "Completed preopen candle evidence or its supported boundary changes",
)
OVERNIGHT_SHARE_TURNOVER = IndicatorDefinition(
    "overnight_share_turnover_percent", 1,
    "Overnight share turnover", "percent", (OVERNIGHT_REPORTED_VOLUME.definition_id,),
    "Overnight reported volume or visible shares-outstanding reference changes",
)
INDICATOR_DEFINITIONS: Mapping[str, IndicatorDefinition] = MappingProxyType({
    definition.definition_id: definition
    for definition in (
        REGULAR_SESSION_VOLUME, REGULAR_SESSION_TURNOVER,
        RELATIVE_REGULAR_SESSION_VOLUME, QUOTE_COUNTER_VOLUME, QUOTE_COUNTER_TURNOVER,
        ROLLING_QUOTE_COUNTER_VOLUME, ROLLING_QUOTE_DAILY_CANDLE_RATIO,
        SESSION_POSITIVE_RANGE, SESSION_NEGATIVE_RANGE, SESSION_PRICE_RANGE,
        OVERNIGHT_REPORTED_VOLUME, OVERNIGHT_SHARE_TURNOVER,
    )
})


@dataclass(frozen=True, slots=True)
class IndicatorResult:
    definition_id: str
    definition_version: int
    value: int | float | None
    unit: str
    status: str
    reason: str
    through_utc: datetime | None
    dependencies: tuple[str, ...]


def result_for(
    definition: IndicatorDefinition, *, value: int | float | None,
    status: str, reason: str, through_utc: datetime | None,
) -> IndicatorResult:
    if status not in {"ready", "partial", "waiting", "unavailable"}:
        raise ValueError("Unknown indicator status")
    if through_utc is not None and (
        through_utc.tzinfo is None or through_utc.utcoffset() is None
    ):
        raise ValueError("Indicator time boundary must be timezone-aware")
    return IndicatorResult(
        definition.definition_id, definition.version, value, definition.unit,
        status, reason,
        through_utc.astimezone(timezone.utc) if through_utc is not None else None,
        definition.dependencies,
    )


def valid_share_count(value: object) -> int | None:
    """Normalize a positive integral share count; booleans are never counts."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value) if value > 0 else None
    return None


def calculate_regular_session_volume(
    total_completed_bar_volume: int | None,
    preopen_completed_bar_volume: int | None, *,
    through_utc: datetime | None,
    status: str = "ready",
    reason: str = "Volume from returned completed regular-session bars.",
    volume_scale: int = 1,
) -> IndicatorResult:
    """Subtract compatible preopen volume from the same completed-bar dataset.

    Coverage is supplied by the adapter; this arithmetic does not certify that
    missing provider bars represent zero activity or that quote counters match.
    """
    definition = REGULAR_SESSION_VOLUME
    if type(volume_scale) is not int or volume_scale not in (1, MICROSHARES_PER_SHARE):
        raise ValueError("Unsupported candle volume scale")
    if status in {"waiting", "unavailable"}:
        return result_for(
            definition, value=None, status=status, reason=reason,
            through_utc=through_utc,
        )
    inputs = (total_completed_bar_volume, preopen_completed_bar_volume)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
           for value in inputs):
        return result_for(
            definition, value=None, status="unavailable",
            reason="Compatible nonnegative integer bar-volume inputs are required.",
            through_utc=through_utc,
        )
    if preopen_completed_bar_volume > total_completed_bar_volume:
        return result_for(
            definition, value=None, status="unavailable",
            reason="Preopen volume exceeds total volume; the inputs are incompatible.",
            through_utc=through_utc,
        )
    value = total_completed_bar_volume - preopen_completed_bar_volume
    if volume_scale == MICROSHARES_PER_SHARE:
        value = publish_microshares(value)
        if value is None:
            status, reason = "unavailable", "Exact reported candle volume exceeds numeric publication precision."
    return result_for(
        definition, value=value, status=status, reason=reason, through_utc=through_utc,
    )


def calculate_regular_session_turnover(
    volume: IndicatorResult, shares_outstanding: object, *,
    shares_reason: str = "Shares outstanding must be a positive whole-share value.",
) -> IndicatorResult:
    """Consume #3 explicitly; #4 has no price or market-capitalization input."""
    if (volume.definition_id != REGULAR_SESSION_VOLUME.definition_id
            or volume.definition_version != REGULAR_SESSION_VOLUME.version
            or volume.unit != "shares"):
        raise ValueError("Turnover requires the registered regular-session volume result")
    if volume.value is None or volume.status in {"waiting", "unavailable"}:
        return result_for(
            REGULAR_SESSION_TURNOVER, value=None, status=volume.status,
            reason=volume.reason, through_utc=volume.through_utc,
        )
    shares = valid_share_count(shares_outstanding)
    if shares is None:
        return result_for(
            REGULAR_SESSION_TURNOVER, value=None, status="unavailable",
            reason=shares_reason, through_utc=volume.through_utc,
        )
    return result_for(
        REGULAR_SESSION_TURNOVER, value=100 * volume.value / shares,
        status=volume.status,
        reason=("100 × regular-session bar volume / shares outstanding. " + volume.reason
                if volume.status == "ready" else volume.reason),
        through_utc=volume.through_utc,
    )


def calculate_relative_regular_session_volume(
    volume: IndicatorResult, median_cumulative_volume: int | float | None, *,
    baseline_through_utc: datetime | None,
    baseline_status: str = "ready",
    baseline_reason: str = "Matched cumulative volume from the prior 30 sessions.",
    volume_coverage_complete: bool = True,
) -> IndicatorResult:
    """Compare #3 with a historical cumulative median at exactly its boundary.

    The adapter certifies the source, sample count and coverage. A stale tail
    may still support an explicitly partial comparison at its earlier boundary;
    a gap before that boundary cannot support a cumulative-volume ratio.
    """
    if (volume.definition_id != REGULAR_SESSION_VOLUME.definition_id
            or volume.definition_version != REGULAR_SESSION_VOLUME.version
            or volume.unit != "shares"):
        raise ValueError("Relative volume requires the registered regular-session volume result")
    definition = RELATIVE_REGULAR_SESSION_VOLUME

    def result(value=None, status="unavailable", reason=baseline_reason):
        return result_for(
            definition, value=value, status=status, reason=reason,
            through_utc=volume.through_utc,
        )

    if volume.value is None or volume.status in {"waiting", "unavailable"}:
        return result(status=volume.status, reason=volume.reason)
    if not volume_coverage_complete:
        return result(reason="The current cumulative volume has missing earlier intervals; a same-time comparison is unavailable.")
    if baseline_status != "ready":
        return result(status="waiting" if baseline_status == "waiting" else "unavailable")
    if (baseline_through_utc is None or baseline_through_utc.utcoffset() is None
            or volume.through_utc is None
            or baseline_through_utc.astimezone(timezone.utc) != volume.through_utc):
        return result(reason="The historical median and current volume do not have the same time boundary.")
    if (isinstance(median_cumulative_volume, bool)
            or not isinstance(median_cumulative_volume, (int, float))
            or not math.isfinite(median_cumulative_volume)
            or median_cumulative_volume < 0):
        return result(reason="A finite, nonnegative historical cumulative-volume median is required.")
    if median_cumulative_volume == 0:
        return result(reason="The historical cumulative-volume median is zero; the ratio is undefined.")
    if not valid_reported_shares(volume.value):
        return result(reason="Current cumulative reported volume must be finite and nonnegative.")
    reason = baseline_reason + " " + volume.reason
    if volume.status == "partial":
        reason = "Comparison uses the displayed earlier volume boundary. " + reason
    return result(
        value=volume.value / median_cumulative_volume,
        status=volume.status, reason=reason,
    )


def valid_volume_count(value: object) -> int | None:
    """Accept nonnegative integral counters, not booleans or missing fields."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer() and value >= 0:
        return int(value)
    return None


def calculate_quote_counter_volume(
    current: object, reference: object, *, through_utc: datetime | None,
    status: str, reason: str,
) -> IndicatorResult:
    """Subtract compatible quote counters; never substitute a candle volume."""
    q, q0 = valid_volume_count(current), valid_volume_count(reference)
    if status in {"waiting", "unavailable"}:
        return result_for(QUOTE_COUNTER_VOLUME, value=None, status=status,
                          reason=reason, through_utc=through_utc)
    if q is None or q0 is None or q < q0:
        return result_for(QUOTE_COUNTER_VOLUME, value=None, status="unavailable",
                          reason="Valid nondecreasing quote counters are required.",
                          through_utc=through_utc)
    return result_for(QUOTE_COUNTER_VOLUME, value=q-q0, status=status,
                      reason=reason, through_utc=through_utc)


def calculate_quote_counter_turnover(
    volume: IndicatorResult, shares_outstanding: object, *,
    shares_reason: str = "Shares outstanding must be a positive whole-share value.",
) -> IndicatorResult:
    if (volume.definition_id != QUOTE_COUNTER_VOLUME.definition_id
            or volume.definition_version != QUOTE_COUNTER_VOLUME.version
            or volume.unit != "shares"):
        raise ValueError("Quote turnover requires the registered quote-counter volume result")
    if volume.value is None or volume.status in {"waiting", "unavailable"}:
        return result_for(QUOTE_COUNTER_TURNOVER, value=None, status=volume.status,
                          reason=volume.reason, through_utc=volume.through_utc)
    shares = valid_share_count(shares_outstanding)
    value = valid_volume_count(volume.value)
    if shares is None or value is None:
        return result_for(QUOTE_COUNTER_TURNOVER, value=None, status="unavailable",
                          reason=shares_reason if shares is None else "Invalid quote volume.",
                          through_utc=volume.through_utc)
    return result_for(QUOTE_COUNTER_TURNOVER, value=100*value/shares,
                      status=volume.status, reason=volume.reason, through_utc=volume.through_utc)


def calculate_rolling_quote_daily_ratio(
    rolling_volume: IndicatorResult, median_daily_candle_volume: int | float | None, *,
    reference_status: str, reference_reason: str,
) -> IndicatorResult:
    """Explicitly mixed-basis approximation, not a compatible quote-volume ratio."""
    if (rolling_volume.definition_id != ROLLING_QUOTE_COUNTER_VOLUME.definition_id
            or rolling_volume.definition_version != ROLLING_QUOTE_COUNTER_VOLUME.version
            or rolling_volume.unit != "shares"):
        raise ValueError("Rolling normalization requires the registered rolling quote-counter result")

    def result(value, status, reason):
        return result_for(ROLLING_QUOTE_DAILY_CANDLE_RATIO, value=value, status=status,
                          reason=reason, through_utc=rolling_volume.through_utc)

    if rolling_volume.value is None or rolling_volume.status in {"waiting", "unavailable"}:
        return result(None, rolling_volume.status, rolling_volume.reason)
    if reference_status != "ready":
        return result(None, "waiting" if reference_status == "waiting" else "unavailable",
                      reference_reason)
    if (isinstance(median_daily_candle_volume, bool)
            or not isinstance(median_daily_candle_volume, (int, float))
            or not math.isfinite(median_daily_candle_volume)
            or median_daily_candle_volume <= 0):
        return result(None, "unavailable",
                      "A positive finite historical daily candle median is required; zero is undefined.")
    numerator = valid_volume_count(rolling_volume.value)
    if numerator is None:
        return result(None, "unavailable", "Invalid rolling quote-counter increase.")
    return result(numerator / median_daily_candle_volume, rolling_volume.status,
                  "Experimental mixed-basis approximation: rolling quote-counter increase / "
                  "median full regular-session five-minute candle volume over 30 prior sessions. "
                  + rolling_volume.reason)


def normalize_price_triplet(open_price, high_price, low_price) -> tuple[float, float, float] | None:
    """Validate one coherent positive finite opening/high/low price snapshot."""
    values = (open_price, high_price, low_price)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    try:
        opening, high, low = (float(v) for v in values)
    except (ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) and v > 0 for v in (opening, high, low)):
        return None
    if not low <= opening <= high:
        return None
    return opening, high, low


def calculate_price_ranges(
    open_price, high_price, low_price, *, through_utc: datetime | None,
    status: str = "ready", reason: str = "Calculated from one coherent price snapshot.",
) -> tuple[IndicatorResult, IndicatorResult, IndicatorResult]:
    """Return (Range, pRange, nRange), all in percentage units.

    pRange and nRange share one price reference; Range consumes their sum.
    The caller establishes the data source and availability. Never synthesize
    a missing or inconsistent open/high/low from other quotes.
    """
    if status not in {"ready", "partial", "waiting", "unavailable"}:
        raise ValueError("Unknown indicator status")

    def result(definition, value=None):
        return result_for(definition, value=value, status=status, reason=reason,
                          through_utc=through_utc)

    if status in {"ready", "partial"}:
        triplet = normalize_price_triplet(open_price, high_price, low_price)
        if triplet is not None:
            opening, high, low = triplet
            positive = 100 * ((high - opening) / opening)
            negative = 100 * ((opening - low) / opening)
            combined = positive + negative
            if all(math.isfinite(v) for v in (positive, negative, combined)):
                p = result(SESSION_POSITIVE_RANGE, positive)
                n = result(SESSION_NEGATIVE_RANGE, negative)
                total = result(SESSION_PRICE_RANGE, p.value + n.value)
                return total, p, n
        status = "unavailable"
        reason = "Coherent positive finite prices with low <= open <= high and finite ranges are required."
    return (result(SESSION_PRICE_RANGE), result(SESSION_POSITIVE_RANGE),
            result(SESSION_NEGATIVE_RANGE))



def calculate_overnight_reported_volume(
    volume: int | None, *, through_utc: datetime | None, status: str, reason: str,
    volume_scale: int = 1,
) -> IndicatorResult:
    """The caller establishes successful acquisition and the sparse-bar policy."""
    if type(volume_scale) is not int or volume_scale not in (1, MICROSHARES_PER_SHARE):
        raise ValueError("Unsupported candle volume scale")
    if status in {"waiting", "unavailable"}:
        volume = None
    elif isinstance(volume, bool) or not isinstance(volume, int) or volume < 0:
        volume, status = None, "unavailable"
        reason = "A nonnegative integer reported overnight volume is required."
    elif volume_scale == MICROSHARES_PER_SHARE:
        volume = publish_microshares(volume)
        if volume is None:
            status, reason = "unavailable", "Exact reported overnight volume exceeds numeric publication precision."
    return result_for(OVERNIGHT_REPORTED_VOLUME, value=volume, status=status,
                      reason=reason, through_utc=through_utc)


def calculate_overnight_share_turnover(
    volume: IndicatorResult, shares_outstanding: object, *,
    shares_reason: str = "Shares outstanding must be a positive whole-share value.",
) -> IndicatorResult:
    """Indicator #2 consumes the registered midnight-to-open volume primitive."""
    if (volume.definition_id != OVERNIGHT_REPORTED_VOLUME.definition_id
            or volume.definition_version != OVERNIGHT_REPORTED_VOLUME.version
            or volume.unit != "shares"):
        raise ValueError("Overnight turnover requires the registered overnight volume result")
    status, reason, value = volume.status, volume.reason, None
    if status in {"ready", "partial"}:
        shares = valid_share_count(shares_outstanding)
        count = volume.value
        if shares is None or not valid_reported_shares(count):
            status = "unavailable"
            reason = shares_reason if shares is None else "Invalid reported overnight volume."
        else:
            value = 100 * count / shares
    return result_for(OVERNIGHT_SHARE_TURNOVER, value=value, status=status,
                      reason=reason, through_utc=volume.through_utc)
