"""Read-only completed-bar adapter for volume and share-turnover indicators.

Every evaluation is a pure snapshot calculation. Repeated refreshes, historical
seeks and replacement/corrected datasets cannot accumulate volume twice. The
bounded selected-symbol daily bar set is small; a general runtime is unnecessary.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from .indicator_core import (
    IndicatorResult, calculate_regular_session_turnover,
    calculate_regular_session_volume, calculate_relative_regular_session_volume,
    valid_share_count, calculate_rolling_quote_daily_ratio,
    calculate_overnight_reported_volume, calculate_overnight_share_turnover,
)
from .history_stats import DEFINITION_VERSION, BaselinePoint, PreparedBaseline
from .price_range_indicators import PriceRangeSnapshot, build_price_range_snapshot
from .observation_overlay import ET, OHLCV_INTERVAL, ObservationOverlayData
from .quote_volume_indicators import (
    DEFAULT_ROLLING_SECONDS, QuoteCounterSnapshot, build_quote_counter_snapshot,
)

UTC = timezone.utc


@dataclass(frozen=True, slots=True)
class OvernightIndicatorSnapshot:
    volume: IndicatorResult
    turnover: IndicatorResult
    window_start_utc: datetime | None
    window_end_utc: datetime | None
    supported_through_utc: datetime | None
    expected_intervals: int | None
    supported_intervals: int
    returned_intervals: int
    omitted_intervals: int | None
    zero_from_regular_evidence: bool


@dataclass(frozen=True, slots=True)
class VolumeIndicatorSnapshot:
    symbol: str
    session_date: date
    cutoff_utc: datetime
    volume: IndicatorResult
    turnover: IndicatorResult
    shares_outstanding: int | None
    shares_observed_at_utc: datetime | None
    shares_acquisition_id: str | None
    source_id: str | None
    source_received_at_utc: datetime | None
    availability_policy: str
    regular_bar_count: int
    expected_bar_count: int
    missing_intervals: tuple[datetime, ...]
    stale_tail: bool
    omitted_interval_count: int
    total_completed_bar_volume: int | None
    preopen_completed_bar_volume: int | None
    relative_volume: IndicatorResult
    baseline: PreparedBaseline | None
    baseline_point: BaselinePoint | None
    quote_counter: QuoteCounterSnapshot | None = None
    rolling_daily_ratio: IndicatorResult | None = None
    rolling_daily_point: BaselinePoint | None = None
    price_ranges: PriceRangeSnapshot | None = None
    overnight: OvernightIndicatorSnapshot | None = None


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Indicator timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _session_bounds(day, opening, closing):
    try:
        start, stop = _utc(opening), _utc(closing)
    except (TypeError, ValueError):
        return None
    if (start >= stop or start.astimezone(ET).date() != day
            or stop.astimezone(ET).date() != day):
        return None
    # The input adapter is explicitly five-minute data. Do not split a bar
    # across a supplied boundary and pretend its partial volume is known.
    if any(value.second or value.microsecond or value.minute % 5
           for value in (start, stop)):
        return None
    return start, stop


def _shares_reference(overlay, cutoff):
    shares = observed = acquisition = None
    reason = "Shares outstanding are unavailable in visible quote observations."
    eligible = sorted(
        (point for point in overlay.quote_points
         if point.status == "quote"
         and _utc(point.available_at_utc) <= cutoff
         and point.available_at_utc.astimezone(ET).date() == overlay.session_date),
        key=lambda point: (_utc(point.available_at_utc), point.acquisition_id),
    )
    for point in eligible:
        # Normalization represents absent provider fields as None. Missing
        # updates can carry a same-session reference; invalid stated values
        # invalidate it until a later valid reference is observed.
        raw = point.values.get("shares_outstanding")
        if raw is None:
            continue
        shares = valid_share_count(raw)
        observed = _utc(point.available_at_utc)
        acquisition = point.acquisition_id
        reason = ("Latest stated shares-outstanding value is invalid."
                  if shares is None else "")
    return shares, observed, acquisition, reason


def _overnight_snapshot(overlay, *, bounds, cutoff, live_mode, shares, shares_reason):
    """Sum returned same-date preopen bars, independently of regular volume readiness.

    An empty preopen interval becomes zero reported volume only when its
    entire request range is supported AND a regular bar is already visible.
    Historical modeled bar availability cannot borrow future nonempty evidence.
    """
    start = datetime.combine(overlay.session_date, time.min, ET).astimezone(UTC)
    opening = bounds[0] if bounds else None
    expected = (opening-start)//OHLCV_INTERVAL if opening is not None else None

    def assemble(status, reason, *, value=None, through=None, count=0, returned=0,
                 omitted=None, zero_from_regular=False):
        volume = calculate_overnight_reported_volume(
            value, through_utc=through if value is not None else None,
            status=status, reason=reason,
        )
        turnover = calculate_overnight_share_turnover(volume, shares, shares_reason=shares_reason)
        return OvernightIndicatorSnapshot(
            volume, turnover, start, opening, through, expected, count, returned,
            omitted, zero_from_regular,
        )

    if bounds is None or cutoff.astimezone(ET).date() != overlay.session_date or opening <= start:
        return assemble("unavailable", "A valid matching session schedule and evaluation date are required.")
    cache = overlay.cache
    if cache is None:
        return assemble("waiting", "Waiting for matching preopen five-minute candle evidence.")
    if cache.symbol != overlay.symbol or cache.session_date != overlay.session_date:
        return assemble("unavailable", "The bar dataset does not match the selected symbol and session.")
    received = _utc(cache.acquired_at_utc)
    if live_mode and received > cutoff:
        return assemble("waiting", "The preopen candle dataset had not been received by the evaluation time.")
    if _utc(cache.request_start_et) > start:
        return assemble("unavailable", "The request starts after midnight ET; the overnight opening prefix is unknown.")
    # Cache construction validates candle identity, interval alignment and
    # uniqueness. Check the supplied projection too, as for regular volume.
    cache_by_start = {bar.start_et: bar for bar in cache.candles}
    seen = set()
    for bar in overlay.candles:
        if bar.start_et in seen or cache_by_start.get(bar.start_et) != bar:
            return assemble("unavailable", "Visible bars do not match their source dataset.")
        seen.add(bar.start_et)

    supported_end = min(cutoff, bounds[1], received, _utc(cache.request_end_et))
    count = max(0, (min(supported_end, opening)-start)//OHLCV_INTERVAL)
    through = start + count*OHLCV_INTERVAL
    if not count:
        return assemble("waiting", "Waiting for the first supported completed preopen interval.", through=through)
    visible = tuple(bar for bar in cache.candles if _utc(bar.end_et) <= supported_end)
    preopen = tuple(bar for bar in visible if start <= _utc(bar.start_et) and _utc(bar.end_et) <= through)
    full = through == opening
    regular_visible = any(opening <= _utc(bar.start_et) for bar in visible)
    if not preopen and not (full and regular_visible):
        return assemble("waiting", "No returned completed preopen candle or eligible regular-session evidence establishes reported overnight volume.",
                        through=through, count=count)
    omitted = count-len(preopen)
    reason = "Sum of returned completed midnight-to-opening Schwab five-minute candle volumes."
    if omitted:
        reason += f" {omitted} omitted preopen interval(s) in the supported range contribute no reported volume under the sparse-candle policy."
    if not preopen:
        reason += " Full preopen request coverage and a visible regular-session candle support zero reported overnight volume; exact zero trading is not established."
    if not full:
        reason += " Partial accumulation through the supported boundary; full overnight volume is not yet established."
    return assemble("ready" if full else "partial", reason,
                    value=sum(bar.volume for bar in preopen), through=through,
                    count=count, returned=len(preopen), omitted=omitted,
                    zero_from_regular=not preopen)


def _relative_volume(
    volume, *, overlay, bounds, baseline, baseline_error, live_mode, cutoff,
):
    """Validate the historical input independently of the current volume pair."""
    point = None
    accepted = None
    status = "waiting"
    reason = "Historical comparison has not been prepared for this symbol and session."
    if baseline_error:
        status, reason = "unavailable", "Historical comparison could not be read: " + baseline_error
    elif baseline is not None:
        if (baseline.symbol != overlay.symbol
                or baseline.target_session != overlay.session_date
                or baseline.lookback_sessions != 30
                or baseline.definition_version != DEFINITION_VERSION
                or baseline.provider != "Schwab"
                or baseline.volume_basis != "schwab_price_history_5m_as_returned_v1"
                or bounds is None
                or (baseline.target_open_utc, baseline.target_close_utc) != bounds
                or (overlay.cache is not None and overlay.cache.provider != baseline.provider)):
            status, reason = "unavailable", "Historical comparison does not match this symbol, session, schedule or volume basis."
        elif live_mode and _utc(baseline.prepared_at_utc) > cutoff:
            reason = "Historical comparison had not been prepared by the evaluation time."
        else:
            accepted = baseline
            point = baseline.point_at(volume.through_utc) if volume.through_utc else None
            if point is None:
                status, reason = "unavailable", "The historical comparison has no matching volume boundary."
            elif point.expected_sessions != 30 or point.contributing_sessions != 30 or point.median_volume is None:
                status = "unavailable"
                reason = (
                    f"Historical coverage at this boundary: {point.contributing_sessions} of "
                    "30 prior sessions. Entirely empty or uncaptured sessions remain unknown."
                )
            else:
                status = "ready"
                reason = "Current cumulative reported volume / median at the same time over 30 prior sessions."
    relative = calculate_relative_regular_session_volume(
        volume, point.median_volume if point is not None else None,
        baseline_through_utc=volume.through_utc if point is not None else None,
        baseline_status=status, baseline_reason=reason,
    )
    return relative, accepted, point


def _rolling_daily_ratio(
    rolling, *, accepted_baseline, requested_baseline, baseline_error,
    live_mode, cutoff,
):
    """Reuse the prepared full-day point without acquiring or summing new bars.

    A shortened target has no 16:00 point in the existing same-time curve.
    Do not mistake its target-close cumulative median for a full-day median.
    """
    point = None
    status = "waiting"
    reason = "Historical full-session candle median has not been prepared."
    if baseline_error:
        status, reason = "unavailable", "Historical reference could not be read: " + baseline_error
    elif accepted_baseline is None and requested_baseline is not None:
        if live_mode and _utc(requested_baseline.prepared_at_utc) > cutoff:
            reason = "Historical reference had not been prepared by the evaluation time."
        else:
            status, reason = "unavailable", "Historical reference does not match the symbol, session, schedule or basis."
    elif accepted_baseline is not None:
        if accepted_baseline.target_close_utc.astimezone(ET).time() != time(16, 0):
            status, reason = "unavailable", (
                "No full-day median in the shortened target-session reference; "
                "the shortened target-close point is not a daily total."
            )
        else:
            point = accepted_baseline.point_at(accepted_baseline.target_close_utc)
            if point is None:
                status, reason = "unavailable", "Prepared reference has no full-day boundary."
            elif (point.expected_sessions != 30 or point.contributing_sessions != 30
                  or point.missing_sessions or point.median_volume is None):
                status, reason = "unavailable", (
                    f"Full-day historical coverage: {point.contributing_sessions} of 30 prior sessions."
                )
            else:
                status, reason = "ready", "Prepared full regular-session candle median."
    result = calculate_rolling_quote_daily_ratio(
        rolling.volume, point.median_volume if point is not None else None,
        reference_status=status, reference_reason=reason,
    )
    return result, point


def build_volume_indicator_snapshot(
    overlay: ObservationOverlayData, *,
    session_open: datetime | None = None,
    session_close: datetime | None = None,
    live_mode: bool = False,
    evaluation_time_utc: datetime | None = None,
    baseline: PreparedBaseline | None = None,
    baseline_error: str | None = None,
    rolling_seconds: int = DEFAULT_ROLLING_SECONDS,
) -> VolumeIndicatorSnapshot:
    """Evaluate #3 and #4 with supplied session bounds and explicit time policy.

    Historical evaluation uses the replay cursor and models bars as available
    at completion. Live evaluation additionally requires recorded cache receipt.
    No wall clock, provider access, file access, or collection change occurs here.
    """
    replay_cutoff = _utc(overlay.replay_time_utc)
    cutoff = replay_cutoff
    if evaluation_time_utc is not None:
        evaluation = _utc(evaluation_time_utc)
        cutoff = evaluation if live_mode else min(replay_cutoff, evaluation)
    shares, shares_observed, shares_acquisition, shares_reason = _shares_reference(
        overlay, cutoff,
    )
    cache = overlay.cache
    received = _utc(cache.acquired_at_utc) if cache else None
    source_id = (f"{cache.provider}:{cache.symbol}:{cache.session_date}:"
                 f"{cache.source_payload_sha256}" if cache else None)
    policy = "recorded_receipt" if live_mode else "modeled_bar_completion"
    bounds = _session_bounds(overlay.session_date, session_open, session_close)
    quote_counter = build_quote_counter_snapshot(
        overlay, bounds=bounds, cutoff=cutoff, shares_outstanding=shares,
        shares_reason=shares_reason, rolling_seconds=rolling_seconds,
    )

    price_ranges = build_price_range_snapshot(overlay, bounds=bounds, cutoff=cutoff)
    overnight = _overnight_snapshot(overlay, bounds=bounds, cutoff=cutoff, live_mode=live_mode,
                                    shares=shares, shares_reason=shares_reason)

    def assemble(*, total=None, preopen=None, through=None, status="unavailable",
                 reason, count=0, expected=0, missing=(), stale=False, omitted=0):
        volume = calculate_regular_session_volume(
            total, preopen, through_utc=through, status=status, reason=reason,
        )
        turnover = calculate_regular_session_turnover(
            volume, shares, shares_reason=shares_reason,
        )
        relative, matched_baseline, baseline_point = _relative_volume(
            volume, overlay=overlay, bounds=bounds, baseline=baseline,
            baseline_error=baseline_error, live_mode=live_mode, cutoff=cutoff,
        )
        rolling_daily_ratio, rolling_daily_point = _rolling_daily_ratio(
            quote_counter.rolling, accepted_baseline=matched_baseline,
            requested_baseline=baseline, baseline_error=baseline_error,
            live_mode=live_mode, cutoff=cutoff,
        )
        return VolumeIndicatorSnapshot(
            overlay.symbol, overlay.session_date, cutoff, volume, turnover,
            shares, shares_observed, shares_acquisition, source_id, received,
            policy, count, expected, missing, stale, omitted, total, preopen,
            relative, matched_baseline, baseline_point, quote_counter,
            rolling_daily_ratio, rolling_daily_point, price_ranges, overnight,
        )

    if bounds is None:
        return assemble(reason="Regular-session opening and closing times are unavailable or invalid.")
    start, stop = bounds
    if cutoff.astimezone(ET).date() != overlay.session_date:
        return assemble(reason="Evaluation date does not match the selected session.")
    elapsed = max(min(cutoff, stop) - start, OHLCV_INTERVAL * 0)
    expected_count = elapsed // OHLCV_INTERVAL
    expected_starts = tuple(start + index * OHLCV_INTERVAL
                            for index in range(expected_count))
    if cutoff < start:
        return assemble(status="waiting", reason="The regular session has not opened.")
    if cache is None:
        return assemble(status="waiting", expected=expected_count,
                        missing=expected_starts, stale=bool(expected_count),
                        reason="Waiting for a completed five-minute bar dataset.")
    if cache.symbol != overlay.symbol or cache.session_date != overlay.session_date:
        return assemble(reason="The bar dataset does not match the selected symbol and session.")
    if live_mode and received > cutoff:
        return assemble(status="waiting", expected=expected_count,
                        missing=expected_starts, stale=bool(expected_count),
                        reason="The completed-bar dataset had not been received by the evaluation time.")

    if _utc(cache.request_start_et) > start:
        return assemble(reason="The OHLCV request starts after the regular open; cumulative volume is unknown.")

    # Never extend beyond the successful request, its receipt, the evaluation
    # cutoff, or the actual close. Floor to a fully completed five-minute boundary.
    supported_end = min(cutoff, stop, received, _utc(cache.request_end_et))
    supported_count = max(0, (supported_end - start) // OHLCV_INTERVAL)
    through = start + supported_count * OHLCV_INTERVAL
    seen = set()
    cache_by_start = {bar.start_et: bar for bar in cache.candles}
    for bar in overlay.candles:
        if bar.symbol != overlay.symbol or bar.start_et.date() != overlay.session_date:
            return assemble(reason="A bar belongs to another symbol or session.")
        if bar.start_et in seen:
            return assemble(reason="The bar dataset contains duplicate intervals.")
        seen.add(bar.start_et)
        if cache_by_start.get(bar.start_et) != bar:
            return assemble(reason="Visible bars do not match their source dataset.")
    # Use the validated source, not an incomplete replay projection, to decide
    # whether a candle was actually omitted by the provider. The same explicit
    # boundary gates every bar, even if the snapshot contains future candles.
    eligible = tuple(bar for bar in cache.candles if _utc(bar.end_et) <= through
                     and _utc(bar.end_et) <= supported_end)
    regular = tuple(bar for bar in eligible if _utc(bar.start_et) >= start)
    present = {_utc(bar.start_et) for bar in regular}
    missing = tuple(value for value in expected_starts if value not in present)
    tail = expected_count - supported_count
    if not regular:
        return assemble(status="waiting", expected=expected_count, missing=missing,
                        stale=bool(tail),
                        reason="Waiting for the first returned completed regular-session bar; an empty session is not established zero volume.")

    omitted = supported_count - len(regular)
    parts = ["Volume from returned completed regular-session bars."]
    if omitted:
        parts.append(f"{omitted} omitted five-minute interval(s) within the acquired range contribute no reported volume under the Schwab sparse-bar policy.")
    if tail:
        parts.append(f"Latest {tail} completed five-minute interval(s) are outside the supported acquisition boundary.")
    total = sum(bar.volume for bar in eligible)
    preopen = sum(bar.volume for bar in eligible if _utc(bar.start_et) < start)
    return assemble(
        total=total, preopen=preopen, through=through, status="partial" if tail else "ready",
        reason=" ".join(parts), count=len(regular), expected=expected_count,
        missing=missing, stale=bool(tail), omitted=omitted,
    )
