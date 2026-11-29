"""Read-only completed-bar adapter for volume and share-turnover indicators.

Every evaluation is a pure snapshot calculation. Repeated refreshes, historical
seeks and replacement/corrected datasets cannot accumulate volume twice. The
bounded selected-symbol daily bar set is small; a general runtime is unnecessary.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from .indicator_core import (
    IndicatorResult, calculate_regular_session_turnover,
    calculate_regular_session_volume, valid_share_count,
)
from .observation_overlay import ET, OHLCV_INTERVAL, ObservationOverlayData

UTC = timezone.utc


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
    internal_gap_count: int
    total_completed_bar_volume: int | None
    preopen_completed_bar_volume: int | None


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


def build_volume_indicator_snapshot(
    overlay: ObservationOverlayData, *,
    session_open: datetime | None = None,
    session_close: datetime | None = None,
    live_mode: bool = False,
    evaluation_time_utc: datetime | None = None,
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

    def assemble(*, total=None, preopen=None, through=None, status="unavailable",
                 reason, count=0, expected=0, missing=(), stale=False, gaps=0):
        volume = calculate_regular_session_volume(
            total, preopen, through_utc=through, status=status, reason=reason,
        )
        turnover = calculate_regular_session_turnover(
            volume, shares, shares_reason=shares_reason,
        )
        return VolumeIndicatorSnapshot(
            overlay.symbol, overlay.session_date, cutoff, volume, turnover,
            shares, shares_observed, shares_acquisition, source_id, received,
            policy, count, expected, missing, stale, gaps, total, preopen,
        )

    bounds = _session_bounds(overlay.session_date, session_open, session_close)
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

    eligible = []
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
        end = _utc(bar.end_et)
        if (end > cutoff or end > stop or end > _utc(cache.request_end_et)
                or (live_mode and end > received)):
            continue
        eligible.append(bar)

    regular = tuple(bar for bar in eligible if _utc(bar.start_et) >= start)
    present = {_utc(bar.start_et) for bar in regular}
    missing = tuple(value for value in expected_starts if value not in present)
    if not regular:
        return assemble(status="waiting", expected=expected_count, missing=missing,
                        stale=bool(expected_count),
                        reason="Waiting for the first completed regular-session bar; missing bars are not zero volume.")

    through = max(_utc(bar.end_et) for bar in regular)
    gaps = sum(value < through - OHLCV_INTERVAL for value in missing)
    tail = sum(value >= through for value in missing)
    parts = []
    if gaps:
        parts.append(f"{gaps} missing earlier five-minute interval(s)")
    if tail:
        parts.append(f"latest {tail} completed five-minute interval(s) not yet available")
    status = "partial" if missing else "ready"
    reason = ("Partial bar-volume sum: " + "; ".join(parts) + ". Missing bars are not treated as zero."
              if missing else "Volume from returned completed regular-session bars.")
    total = sum(bar.volume for bar in eligible)
    preopen = sum(bar.volume for bar in eligible if _utc(bar.start_et) < start)
    return assemble(
        total=total, preopen=preopen, through=through, status=status,
        reason=reason, count=len(regular), expected=expected_count,
        missing=missing, stale=bool(tail), gaps=gaps,
    )
