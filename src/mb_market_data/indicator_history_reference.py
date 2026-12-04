"""Pure prepared-history identity and daily-median adapter shared by both engines."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from .history_stats import BaselinePoint, PreparedBaseline, DEFINITION_VERSION, PROVIDER, VOLUME_BASIS
from .indicator_core import calculate_rolling_quote_daily_ratio
from .observation_overlay import ET


def baseline_matches(baseline, *, symbol, session_date, bounds, cache_provider=None):
    return (
        baseline.symbol == symbol
        and baseline.target_session == session_date
        and baseline.lookback_sessions == 30
        and baseline.definition_version == DEFINITION_VERSION
        and baseline.provider == PROVIDER
        and baseline.volume_basis == VOLUME_BASIS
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
