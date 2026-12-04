"""Experimental, replay-causal quote-counter deltas on the recorded quote basis.

An opening-looking quote is provisional evidence, not a certified 09:30
counter. Otherwise label the delta since the first recorded valid quote.
Never splice candle volumes into a counter delta. The separate explicitly
mixed-basis normalization adapter may compare the rolling numerator with a
prepared candle median; this module supplies only quote-counter results.
No provider, clock, database or collection access occurs here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math

from .indicator_core import (
    IndicatorResult, calculate_quote_counter_volume, calculate_quote_counter_turnover,
    valid_volume_count, ROLLING_QUOTE_COUNTER_VOLUME, result_for,
)
from .observation_overlay import ET, ObservationOverlayData

UTC = timezone.utc
OPENING_REFERENCE_WINDOW = timedelta(seconds=5)
ROLLING_SECONDS_OPTIONS = (15, 30, 60, 120, 300)
DEFAULT_ROLLING_SECONDS = 60
ROLLING_BOUNDARY_TOLERANCE = timedelta(seconds=5)
ROLLING_FRESHNESS_TOLERANCE = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class QuoteCounterSample:
    value: int
    received_at_utc: datetime
    available_at_utc: datetime
    acquisition_id: str
    channel: str
    quote_time_utc: datetime | None
    trade_time_utc: datetime | None
    regular_trade_time_utc: datetime | None


@dataclass(frozen=True, slots=True)
class RollingQuoteWindow:
    volume: IndicatorResult
    requested_seconds: int
    target_start_utc: datetime | None
    reference: QuoteCounterSample | None
    latest: QuoteCounterSample | None
    actual_seconds: float | None
    start_lag_seconds: float | None
    latest_age_seconds: float | None
    sample_count: int
    window_mode: str = "none"


def _rolling_window(samples, *, instant, opening, closing, seconds, latest_outcome_valid):
    """Evaluate already-visible, receipt-sorted samples from one regular session.

    Anchor on the last actual receipt. Clamp the ideal start to the session
    open. While the requested window precedes all observed receipts, expand
    from the first valid receipt; its provider timestamps may support only a
    provisional opening reference. Never extrapolate, interpolate, or cross
    the regular-session boundary. Check all counters from the chosen reference.
    """
    latest = samples[-1]
    nominal_start = latest.received_at_utc - timedelta(seconds=seconds)
    target = max(opening, nominal_start)
    age = (min(instant, closing) - latest.received_at_utc).total_seconds()
    reference = next((s for s in reversed(samples) if s.received_at_utc <= target), None)
    mode = "rolling"
    if nominal_start < opening or reference is None:
        reference = samples[0]
        mode = ("opening_provisional" if _reference_kind(reference, opening) == "provisional_opening"
                else "first_observation_expanding")

    def result(status, reason, value=None, count=0):
        span = (latest.received_at_utc-reference.received_at_utc).total_seconds() if reference else None
        lag = (target-reference.received_at_utc).total_seconds() if reference else None
        return RollingQuoteWindow(
            result_for(ROLLING_QUOTE_COUNTER_VOLUME, value=value, status=status,
                       reason=reason, through_utc=latest.received_at_utc),
            seconds, target, reference, latest, span, lag, age, count, mode,
        )

    window = [s for s in samples if s.received_at_utc >= reference.received_at_utc]
    if mode == "rolling" and target-reference.received_at_utc > ROLLING_BOUNDARY_TOLERANCE:
        return result("unavailable", "Window-start quote is more than 5 seconds before the requested boundary.", count=len(window))
    if any(b.value < a.value or
           (b.received_at_utc == a.received_at_utc and b.value != a.value)
           for a, b in zip(window, window[1:])):
        return result("unavailable", "Quote counter decreased or conflicted inside the sampled window.", count=len(window))
    if latest.received_at_utc <= reference.received_at_utc:
        return result("waiting", "Waiting for a second distinct valid receipt; no elapsed-window volume is established.",
                      count=len(window))
    status = "ready"
    reason = "Observed Schwab quote.totalVolume increase between recorded receipts; not independently verified trade volume."
    if mode == "opening_provisional":
        reason += " Expanding window from a provisional opening quote; exact opening-counter scope is unverified. Not extrapolated to the requested duration."
    elif mode == "first_observation_expanding":
        status = "partial"
        reason += " Expanding window since the first recorded quote; earlier volume is unknown (late admission or missing opening coverage). Not extrapolated to the requested duration."
    if age > ROLLING_FRESHNESS_TOLERANCE.total_seconds():
        status = "partial"
        reason += " Latest receipt is more than 5 seconds old at the evaluation boundary; showing an earlier window."
    if not latest_outcome_valid:
        status = "partial"
        reason += " Latest observed acquisition lacks a valid real-time counter."
    return result(status, reason, latest.value-reference.value, len(window))


@dataclass(frozen=True, slots=True)
class QuoteCounterSnapshot:
    volume: IndicatorResult
    turnover: IndicatorResult
    reference_kind: str
    reference: QuoteCounterSample | None
    latest: QuoteCounterSample | None
    sample_count: int
    decrease_count: int
    rolling: RollingQuoteWindow | None = None


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


def _provider_time(value):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or value <= 0):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _realtime(value):
    return value is True or (type(value) is int and value == 1)


def _reference_kind(sample, opening):
    q, t, r = sample.quote_time_utc, sample.trade_time_utc, sample.regular_trade_time_utc
    if (sample.received_at_utc <= opening + OPENING_REFERENCE_WINDOW
            and q is not None and t is not None and r is not None
            and q < opening and t < opening and r < opening
            and q.astimezone(ET).date() == opening.astimezone(ET).date()
            and t.astimezone(ET).date() == opening.astimezone(ET).date()):
        return "provisional_opening"
    return "first_observation"


def eligible_quote_times(point, *, instant, opening, closing):
    """Shared eligibility for quote-based indicators at an availability cutoff."""
    available = _aware(point.available_at_utc)
    scheduled = _aware(point.scheduled_at_utc)
    if (available is None or scheduled is None or available > instant
            or not opening <= scheduled < closing):
        return None
    received = _aware(point.response_received_at_utc)
    if received is not None and not opening <= received < closing:
        return None
    return available, received


def counter_sample(point, *, available, received):
    """Normalize one eligible outcome; None is not a zero-volume sample."""
    value = valid_volume_count(point.values.get("quote_total_volume"))
    if (received is not None and received <= available
            and point.status == "quote" and _realtime(point.values.get("realtime"))
            and value is not None):
        return QuoteCounterSample(
            value, received, available, point.acquisition_id, point.channel,
            _provider_time(point.values.get("quote_time_ms")),
            _provider_time(point.values.get("quote_trade_time_ms")),
            _provider_time(point.values.get("regular_market_trade_time_ms")),
        )
    return None


def empty_rolling_window(seconds, status, reason):
    return RollingQuoteWindow(
        result_for(ROLLING_QUOTE_COUNTER_VOLUME, value=None, status=status,
                   reason=reason, through_utc=None),
        seconds, None, None, None, None, None, None, 0,
    )


def build_quote_counter_snapshot(
    overlay: ObservationOverlayData, *, bounds, cutoff: datetime,
    shares_outstanding: object, shares_reason: str,
    rolling_seconds: int = DEFAULT_ROLLING_SECONDS,
) -> QuoteCounterSnapshot:
    if type(rolling_seconds) is not int or rolling_seconds not in ROLLING_SECONDS_OPTIONS:
        raise ValueError("Unsupported rolling quote volume window")

    def assemble(status, reason, reference=None, latest=None, kind="none",
                 samples=0, decreases=0, rolling=None):
        if rolling is None:
            rolling = empty_rolling_window(rolling_seconds, status, reason)
        volume = calculate_quote_counter_volume(
            latest.value if latest is not None else None,
            reference.value if reference is not None else None,
            through_utc=latest.received_at_utc if latest is not None else None,
            status=status, reason=reason,
        )
        turnover = calculate_quote_counter_turnover(
            volume, shares_outstanding, shares_reason=shares_reason,
        )
        return QuoteCounterSnapshot(volume, turnover, kind, reference, latest,
                                    samples, decreases, rolling)

    instant = _aware(cutoff)
    if bounds is None or instant is None or instant.astimezone(ET).date() != overlay.session_date:
        return assemble("unavailable", "A valid matching session schedule and evaluation time are required.")
    opening, closing = bounds
    if instant < opening:
        return assemble("waiting", "The regular session has not opened.")

    samples = []
    outcomes = []
    for point in overlay.quote_points:
        times = eligible_quote_times(point, instant=instant, opening=opening, closing=closing)
        if times is None:
            continue
        available, received = times
        sample = counter_sample(point, available=available, received=received)
        if sample is not None:
            samples.append(sample)
        outcomes.append((available, point.acquisition_id, sample is not None))
    if not samples:
        return assemble("waiting" if not outcomes else "unavailable",
                        "No visible valid real-time quote volume with a regular-session receipt.")

    # Use original receipt order among observations committed by the cutoff.
    # Acquisition identity breaks equal-time ties reproducibly. An earlier
    # receipt committed later may refine the first recorded reference.
    samples.sort(key=lambda s: (s.received_at_utc, s.available_at_utc, s.acquisition_id))
    reference, latest = samples[0], samples[-1]
    kind = _reference_kind(reference, opening)
    rolling = _rolling_window(samples, instant=instant, opening=opening, closing=closing,
                              seconds=rolling_seconds, latest_outcome_valid=max(outcomes)[2])
    decreases = sum(b.value < a.value for a, b in zip(samples, samples[1:]))
    conflicting = any(a.received_at_utc == b.received_at_utc and a.value != b.value
                      for a, b in zip(samples, samples[1:]))
    if decreases or conflicting:
        return assemble("unavailable",
                        "Quote counter decreased or conflicted at the same receipt time; no automatic reset or rebasing.",
                        reference, latest, kind, len(samples), decreases, rolling)
    if kind == "provisional_opening":
        status = "ready"
        reason = ("Change from a provisional opening quote with preopen provider timestamps. "
                  "Exact opening-counter scope is unverified.")
    else:
        status = "partial"
        reason = ("Change since the first valid recorded quote, not full regular-session volume; "
                  "no qualifying provisional opening reference.")
    if not max(outcomes)[2]:
        status = "partial"
        reason += " Latest observed outcome lacks a valid real-time counter; showing the last valid receipt."
    if len(samples) == 1:
        reason += " Only the reference is visible; zero change is not zero session volume."
    return assemble(status, reason, reference, latest, kind, len(samples), decreases, rolling)
