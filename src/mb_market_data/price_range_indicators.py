"""Quote-based price excursion snapshots; no provider, file or clock access.

The regular-market trade timestamp gates same-session eligibility, not the
as-of time or proven regular-session scope of Schwab's OH(L) fields.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .indicator_core import IndicatorResult, calculate_price_ranges, normalize_price_triplet
from .observation_overlay import ET, ObservationOverlayData, OverlayQuotePoint
from .quote_volume_indicators import _aware, _provider_time, _realtime


@dataclass(frozen=True, slots=True)
class PriceRangeReference:
    open_price: float
    high_price: float
    low_price: float
    received_at_utc: datetime
    available_at_utc: datetime
    acquisition_id: str
    channel: str
    quote_time_utc: datetime | None
    regular_trade_time_utc: datetime
    freshness_seconds: int


@dataclass(frozen=True, slots=True)
class PriceRangeSnapshot:
    range: IndicatorResult
    p_range: IndicatorResult
    n_range: IndicatorResult
    reference: PriceRangeReference | None
    age_seconds: float | None


def _freshness_seconds(point: OverlayQuotePoint) -> int:
    # A selected symbol may have only slow-tier observations. Use the
    # actual recorded per-run maximum cyclic slot gap plus five seconds,
    # rather than requiring a Hot-like cadence of all symbols.
    seconds = point.poll_seconds
    if (seconds and all(type(s) is int and 0 <= s < 60 for s in seconds)
            and len(set(seconds)) == len(seconds)):
        ordered = sorted(seconds)
        gaps = [b-a for a, b in zip(ordered, ordered[1:])]
        gaps.append(60+ordered[0]-ordered[-1])
        return max(gaps)+5
    # Interleaved-v1 max gaps: 30s Uni, 20s Focus, 4s Hot.
    return {"uni": 35, "focus": 25, "hot": 9}.get(point.channel, 35)


def build_price_range_snapshot(
    overlay: ObservationOverlayData, *, bounds, cutoff: datetime,
) -> PriceRangeSnapshot:
    """Evaluate the latest coherent received OH(L) triple visible at cutoff."""
    instant = _aware(cutoff)

    def assemble(status, reason, ref=None, age=None):
        prices = ((ref.open_price, ref.high_price, ref.low_price)
                  if ref is not None else (None, None, None))
        total, p, n = calculate_price_ranges(
            *prices, through_utc=ref.received_at_utc if ref is not None else None,
            status=status, reason=reason,
        )
        return PriceRangeSnapshot(total, p, n, ref, age)

    if bounds is None or instant is None or instant.astimezone(ET).date() != overlay.session_date:
        return assemble("unavailable", "A valid matching session schedule and evaluation time are required.")
    opening, closing = bounds
    if instant < opening:
        return assemble("waiting", "The regular session has not opened.")

    best = None
    best_key = None
    newest = None
    newest_key = None
    for point in overlay.quote_points:
        available = _aware(point.available_at_utc)
        scheduled = _aware(point.scheduled_at_utc)
        if (available is None or scheduled is None or available > instant
                or not opening <= scheduled < closing):
            continue
        received = _aware(point.response_received_at_utc)
        if received is not None and not opening <= received < closing:
            continue
        # Receipt order governs coherent snapshots; for failed outcomes
        # without a receipt, completion is the only recorded outcome time.
        key = (received or available, available, point.acquisition_id)
        reason = None
        triplet = None
        regular = None
        if received is None or received > available or received > instant:
            reason = "Quote receipt is missing or inconsistent."
        elif point.status != "quote" or not _realtime(point.values.get("realtime")):
            reason = "Acquisition did not return an eligible real-time quote."
        else:
            regular = _provider_time(point.values.get("regular_market_trade_time_ms"))
            if regular is None or not opening <= regular < closing:
                reason = "No same-session regular-market trade timestamp."
            else:
                triplet = normalize_price_triplet(
                    point.values.get("quote_open_price"), point.values.get("quote_high_price"),
                    point.values.get("quote_low_price"),
                )
                if triplet is None:
                    reason = "Missing, invalid or inconsistent quote open/high/low prices."
        if newest_key is None or key > newest_key:
            newest_key, newest = key, reason
        if reason is None and (best_key is None or key > best_key):
            best_key = key
            best = PriceRangeReference(
                *triplet, received, available, point.acquisition_id, point.channel,
                _provider_time(point.values.get("quote_time_ms")), regular,
                _freshness_seconds(point),
            )
    if best is None:
        if newest_key is None:
            return assemble("waiting", "Waiting for a visible regular-session quote with a coherent price reference.")
        return assemble("waiting" if newest == "No same-session regular-market trade timestamp." else "unavailable",
                        newest or "No usable price reference.")
    age = (min(instant, closing) - best.received_at_utc).total_seconds()
    status = "ready"
    reason = ("Experimental Schwab quote.openPrice/highPrice/lowPrice from one real-time quote; "
              "regular-session scope not independently verified.")
    if newest_key > best_key and newest is not None:
        status = "partial"
        reason += " Latest outcome is unusable; showing the last coherent price reference. " + newest
    if age > best.freshness_seconds:
        status = "partial"
        reason += f" Reference receipt exceeds the {best.freshness_seconds}-second freshness allowance."
    # No maximum/minimum clamping: a provider can revise a previously
    # reported extreme. Raw evidence remains unchanged.
    return assemble(status, reason, best, age)
