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


@dataclass(frozen=True, slots=True)
class IndicatorDefinition:
    definition_id: str
    version: int
    name: str
    unit: str
    dependencies: tuple[str, ...]
    update_rule: str


REGULAR_SESSION_VOLUME = IndicatorDefinition(
    "regular_session_volume", 1,
    "Regular-session volume — completed 5-minute bars", "shares", (),
    "Completed-bar dataset, session bounds, or evaluation cutoff changes",
)
REGULAR_SESSION_TURNOVER = IndicatorDefinition(
    "regular_session_turnover_percent", 1,
    "Regular-session share turnover", "percent",
    (REGULAR_SESSION_VOLUME.definition_id,),
    "Regular-session volume or visible shares-outstanding reference changes",
)
INDICATOR_DEFINITIONS: Mapping[str, IndicatorDefinition] = MappingProxyType({
    definition.definition_id: definition
    for definition in (REGULAR_SESSION_VOLUME, REGULAR_SESSION_TURNOVER)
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
) -> IndicatorResult:
    """Subtract compatible preopen volume from the same completed-bar dataset.

    Coverage is supplied by the adapter; this arithmetic does not certify that
    missing provider bars represent zero activity or that quote counters match.
    """
    definition = REGULAR_SESSION_VOLUME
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
    return result_for(
        definition,
        value=total_completed_bar_volume - preopen_completed_bar_volume,
        status=status, reason=reason, through_utc=through_utc,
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
        reason=("100 × regular-session bar volume / shares outstanding."
                if volume.status == "ready" else volume.reason),
        through_utc=volume.through_utc,
    )
