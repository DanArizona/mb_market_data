"""Experimental, replay-causal quote-counter deltas on the recorded quote basis.

An opening-looking quote is provisional evidence, not a certified 09:30
counter. Otherwise label the delta since the first recorded valid quote.
Never splice candle volumes or compare this numerator with a candle median.
No provider, clock, database or collection access occurs here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math

from .indicator_core import (
    IndicatorResult, calculate_quote_counter_volume, calculate_quote_counter_turnover,
    valid_volume_count,
)
from .observation_overlay import ET, ObservationOverlayData

UTC = timezone.utc
OPENING_REFERENCE_WINDOW = timedelta(seconds=5)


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
class QuoteCounterSnapshot:
    volume: IndicatorResult
    turnover: IndicatorResult
    reference_kind: str
    reference: QuoteCounterSample | None
    latest: QuoteCounterSample | None
    sample_count: int
    decrease_count: int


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


def build_quote_counter_snapshot(
    overlay: ObservationOverlayData, *, bounds, cutoff: datetime,
    shares_outstanding: object, shares_reason: str,
) -> QuoteCounterSnapshot:
    def assemble(status, reason, reference=None, latest=None, kind="none",
                 samples=0, decreases=0):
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
                                    samples, decreases)

    instant = _aware(cutoff)
    if bounds is None or instant is None or instant.astimezone(ET).date() != overlay.session_date:
        return assemble("unavailable", "A valid matching session schedule and evaluation time are required.")
    opening, closing = bounds
    if instant < opening:
        return assemble("waiting", "The regular session has not opened.")

    samples = []
    outcomes = []
    for point in overlay.quote_points:
        available = _aware(point.available_at_utc)
        scheduled = _aware(point.scheduled_at_utc)
        if (available is None or scheduled is None or available > instant
                or not opening <= scheduled < closing):
            continue
        received = _aware(point.response_received_at_utc)
        # A failed attempt without a receipt can still expose a stale last value.
        if received is not None and not opening <= received < closing:
            continue
        value = valid_volume_count(point.values.get("quote_total_volume"))
        sample = None
        if (received is not None and received <= available and received <= instant
                and point.status == "quote" and _realtime(point.values.get("realtime"))
                and value is not None):
            sample = QuoteCounterSample(
                value, received, available, point.acquisition_id, point.channel,
                _provider_time(point.values.get("quote_time_ms")),
                _provider_time(point.values.get("quote_trade_time_ms")),
                _provider_time(point.values.get("regular_market_trade_time_ms")),
            )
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
    decreases = sum(b.value < a.value for a, b in zip(samples, samples[1:]))
    conflicting = any(a.received_at_utc == b.received_at_utc and a.value != b.value
                      for a, b in zip(samples, samples[1:]))
    if decreases or conflicting:
        return assemble("unavailable",
                        "Quote counter decreased or conflicted at the same receipt time; no automatic reset or rebasing.",
                        reference, latest, kind, len(samples), decreases)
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
    return assemble(status, reason, reference, latest, kind, len(samples), decreases)
