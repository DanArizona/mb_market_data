"""Pure prepared-history identity and compiled volume-reference adapters."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from .history_stats import BaselinePoint, PreparedBaseline, DEFINITION_VERSION
from .indicator_inputs import CandleBasis, SCHWAB_CANDLE_BASIS
from .indicator_core import calculate_rolling_quote_daily_ratio, calculate_relative_regular_session_volume
from .observation_overlay import ET, OHLCV_INTERVAL


def baseline_matches(baseline, *, symbol, session_date, bounds, cache_provider=None,
                     candle_basis: CandleBasis = SCHWAB_CANDLE_BASIS):
    return (
        baseline.symbol == symbol
        and baseline.target_session == session_date
        and baseline.lookback_sessions == 30
        and baseline.definition_version == DEFINITION_VERSION
        and baseline.provider == candle_basis.provider
        and baseline.volume_basis == candle_basis.volume_basis
        and bounds is not None
        and (baseline.target_open_utc, baseline.target_close_utc) == bounds
        and (cache_provider is None or cache_provider == baseline.provider)
    )


@dataclass(frozen=True, slots=True)
class DailyCandleReference:
    """Compact input: one full-day point, not the entire historical curve."""
    status: str
    reason: str
    point: BaselinePoint | None = None
    prepared_at_utc: datetime | None = None
    source_fingerprint: str | None = None
    request_key: str | None = None

    def normalize(self, rolling, *, live_mode, cutoff):
        status, reason, point = self.status, self.reason, self.point
        if live_mode and self.prepared_at_utc is not None and self.prepared_at_utc > cutoff:
            status = "waiting"
            reason = "Historical reference had not been prepared by the evaluation time."
            point = None
        result = calculate_rolling_quote_daily_ratio(
            rolling.volume, point.median_volume if point is not None else None,
            reference_status=status, reference_reason=reason,
        )
        return result, point


def daily_candle_reference(*, accepted_baseline: PreparedBaseline | None,
                           requested_baseline: PreparedBaseline | None,
                           baseline_error: str | None = None):
    """Compile normalization input once, preserving the existing quality policy.

    A shortened target has no 16:00 point in the current reference contract.
    Missing, incompatible and zero denominators are not replaced by estimates.
    """
    if baseline_error:
        return DailyCandleReference("unavailable", "Historical reference could not be read: " + baseline_error)
    if accepted_baseline is None:
        if requested_baseline is None:
            return DailyCandleReference("waiting", "Historical full-session candle median has not been prepared.")
        return DailyCandleReference(
            "unavailable", "Historical reference does not match the symbol, session, schedule or basis.",
            prepared_at_utc=requested_baseline.prepared_at_utc,
        )
    baseline = accepted_baseline
    point = None
    if baseline.target_close_utc.astimezone(ET).time() != time(16, 0):
        status, reason = "unavailable", (
            "No full-day median in the shortened target-session reference; "
            "the shortened target-close point is not a daily total."
        )
    else:
        point = baseline.point_at(baseline.target_close_utc)
        if point is None:
            status, reason = "unavailable", "Prepared reference has no full-day boundary."
        elif (point.expected_sessions != 30 or point.contributing_sessions != 30
              or point.missing_sessions or point.median_volume is None):
            status, reason = "unavailable", (
                f"Full-day historical coverage: {point.contributing_sessions} of 30 prior sessions."
            )
        else:
            status, reason = "ready", "Prepared full regular-session candle median."
    return DailyCandleReference(status, reason, point, baseline.prepared_at_utc,
                                baseline.source_fingerprint, baseline.request_key)

def _reference_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Historical reference requires timezone-aware boundaries")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class CumulativeCandleReference:
    """Compiled same-time historical medians for one symbol and target session.

    The immutable prepared baseline retains source identity, coverage and
    preparation time. The boundary index is built once per accepted baseline
    rather than searching its points on every volume evaluation. A matched
    baseline does not imply that all its individual points are usable.
    """
    symbol: str
    session_date: date
    opening: datetime
    closing: datetime
    status: str
    reason: str
    baseline: PreparedBaseline | None = None
    points: tuple[BaselinePoint | None, ...] = ()

    @classmethod
    def from_baseline(
        cls, *, symbol: str, session_date: date, session_open: datetime,
        session_close: datetime, baseline: PreparedBaseline | None,
        baseline_error: str | None = None, cache_provider: str | None = None,
        candle_basis: CandleBasis = SCHWAB_CANDLE_BASIS,
    ) -> CumulativeCandleReference:
        opening, closing = _reference_utc(session_open), _reference_utc(session_close)
        if (not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper()
                or opening >= closing
                or opening.astimezone(ET).date() != session_date
                or closing.astimezone(ET).date() != session_date
                or any(t.second or t.microsecond or t.minute % 5 for t in (opening, closing))):
            raise ValueError("Canonical symbol and matching aligned session bounds required")
        identity = (symbol, session_date, opening, closing)
        if baseline_error:
            return cls(*identity, "unavailable",
                       "Historical comparison could not be read: " + baseline_error)
        if baseline is None:
            return cls(*identity, "waiting",
                       "Historical comparison has not been prepared for this symbol and session.")
        if not baseline_matches(baseline, symbol=symbol, session_date=session_date,
                                bounds=(opening, closing), cache_provider=cache_provider,
                                candle_basis=candle_basis):
            return cls(*identity, "unavailable",
                       "Historical comparison does not match this symbol, session, schedule or volume basis.")
        _reference_utc(baseline.prepared_at_utc)
        # As with PreparedBaseline.point_at, retain the first point for each
        # minute. Only actual aligned boundaries in the target schedule enter
        # this index. No interpolation or substitution of a different point.
        by_minute = {}
        for point in baseline.points:
            by_minute.setdefault(point.through_minute, point)
        points = [None]  # at the regular open there is no completed boundary
        for index in range(1, (closing - opening) // OHLCV_INTERVAL + 1):
            local = (opening + index * OHLCV_INTERVAL).astimezone(ET)
            points.append(by_minute.get(local.hour * 60 + local.minute))
        return cls(*identity, "matched", "", baseline, tuple(points))

    def point_at(self, through: datetime | None) -> BaselinePoint | None:
        if through is None or self.baseline is None:
            return None
        instant = _reference_utc(through)
        if not self.opening < instant <= self.closing:
            return None
        index, remainder = divmod(instant - self.opening, OHLCV_INTERVAL)
        return self.points[index] if not remainder else None

    def normalize(self, volume, *, live_mode: bool, cutoff: datetime):
        """Evaluate #5 at the numerator's supported boundary, not wall time.

        The caller must install a reference only once its observation is
        causally available. This adapter additionally enforces the saved
        preparation timestamp in live mode. Retrospective evaluation keeps
        the existing modeled historical-reference policy.
        """
        instant = _reference_utc(cutoff)
        if volume.through_utc is not None and _reference_utc(volume.through_utc) > instant:
            raise ValueError("Volume data boundary is after evaluation time")
        status, reason, point = self.status, self.reason, None
        if self.baseline is not None:
            if live_mode and _reference_utc(self.baseline.prepared_at_utc) > instant:
                status = "waiting"
                reason = "Historical comparison had not been prepared by the evaluation time."
            else:
                point = self.point_at(volume.through_utc)
                if point is None:
                    status = "unavailable"
                    reason = "The historical comparison has no matching volume boundary."
                elif (point.expected_sessions != 30 or point.contributing_sessions != 30
                      or point.median_volume is None):
                    status = "unavailable"
                    reason = (
                        f"Historical coverage at this boundary: {point.contributing_sessions} of "
                        "30 prior sessions. Entirely empty or uncaptured sessions remain unknown."
                    )
                else:
                    status = "ready"
                    reason = "Current cumulative reported volume / median at the same time over 30 prior sessions."
        result = calculate_relative_regular_session_volume(
            volume, point.median_volume if point is not None else None,
            baseline_through_utc=volume.through_utc if point is not None else None,
            baseline_status=status, baseline_reason=reason,
        )
        return result, point
