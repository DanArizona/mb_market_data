"""Prepare the existing 30-session indicator reference from normalized candles.

Only complete, adapter-certified regular-session evidence qualifies. No
provider calls, file writes, clock access, alternate calendar or Schwab cache
changes. The caller selects one immutable snapshot per prior trading session
and retains its raw evidence and coverage manifest.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
import hashlib
import json

from .history_stats import BaselinePoint, DEFINITION_VERSION, HistoryRequest, PreparedBaseline
from .indicator_inputs import CandleBasis, CandleInputBar, CandleInputSnapshot
from .observation_overlay import ET, OHLCV_INTERVAL
from .reported_volume import MICROSHARES_PER_SHARE, publish_half_microshares

CONTRACT = "normalized-certified-candle-history-v1"


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Historical preparation requires aware timestamps")
    return value.astimezone(timezone.utc)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _micros(bar):
    return (bar.volume_micros if isinstance(bar, CandleInputBar)
            else bar.volume * MICROSHARES_PER_SHARE)


def _median(values):
    # The established 30-session lookback has an even number of samples.
    # Sum the middle two exact integers; the result counts half-microshares.
    ordered = sorted(values)
    result = publish_half_microshares(ordered[14] + ordered[15])
    if result is None:
        raise ValueError("Exact historical median exceeds numeric publication precision")
    return result


def prepare_normalized_history(
    request: HistoryRequest, sources: Mapping[date, CandleInputSnapshot], *,
    prepared_at_utc: datetime,
) -> PreparedBaseline:
    """Compile a baseline directly consumable by the existing indicator engine.

    Request schedules must come from the existing exchange-calendar resolver
    or explicitly supplied test schedules. Missing or incomplete sessions
    contribute no median sample; a complete but entirely empty regular
    session remains unknown. In a certified nonempty session, omitted
    intervals contribute zero *reported* volume, not proven zero trading.
    A shortened historical day carries its cumulative total after its close.
    """
    if (not isinstance(request, HistoryRequest) or request.lookback_sessions != 30
            or request.definition_version != DEFINITION_VERSION):
        raise ValueError("Require the existing 30-session historical definition")
    basis = CandleBasis(request.provider, request.volume_basis)
    if not isinstance(sources, Mapping):
        raise TypeError("Supply one selected normalized snapshot per prior session")
    prepared = _utc(prepared_at_utc)
    sessions = {session.day: session for session in request.prior_sessions}
    if any(type(day) is not date or day not in sessions for day in sources):
        raise ValueError("History contains an unexpected or target session")
    if any(_utc(session.closes_at) > prepared for session in request.prior_sessions):
        raise ValueError("A requested prior session has not completed")

    # Distinguish this preparation path from the legacy Schwab HistoryStore
    # request hash, without changing the registered indicator definitions.
    policy = request.to_dict()
    policy["missing_interval_policy"] = "certified_nonempty_regular_session_reported_volume_v1"
    policy["preparation_contract"] = CONTRACT
    policy["numeric_policy"] = "exact_microshares_then_checked_half_microshare_median_v1"
    request_key = _digest(policy)

    manifest = []
    source_ids = []
    curves = {}
    for day, session in sessions.items():
        start, end = _utc(session.opens_at), _utc(session.closes_at)
        if day not in sources:
            manifest.append({"day": str(day), "status": "missing"})
            curves[day] = None
            continue
        snapshot = sources[day]
        if (not isinstance(snapshot, CandleInputSnapshot)
                or snapshot.symbol != request.symbol or snapshot.session_date != day
                or snapshot.basis != basis):
            raise ValueError("Historical snapshot does not match symbol, session or volume basis")
        if snapshot.received_at_utc > prepared:
            raise ValueError("History preparation precedes a selected source receipt")
        bars = {_utc(bar.start_et): _micros(bar) for bar in snapshot.candles
                if start <= _utc(bar.start_et) and _utc(bar.end_et) <= end}
        full = snapshot.covered_start_utc <= start and snapshot.covered_end_utc >= end
        status = "ready" if full and bars else ("empty" if full else "incomplete")
        source_ids.append(snapshot.source_id)
        manifest.append({"day": str(day), "source_id": snapshot.source_id,
                         "start": snapshot.covered_start_utc.isoformat(),
                         "end": snapshot.covered_end_utc.isoformat(),
                         "receipt": snapshot.received_at_utc.isoformat(),
                         "status": status,
                         "regular_volumes": [[t.isoformat(), n] for t,n in sorted(bars.items())]})
        if status != "ready":
            curves[day] = None
            continue
        curve = [(0, 0, 0)]  # cumulative microshares, returned, omitted
        t, total, returned, expected = start, 0, 0, 0
        while t < end:
            expected += 1
            if t in bars:
                total += bars[t]
                returned += 1
            curve.append((total, returned, expected - returned))
            t += OHLCV_INTERVAL
        curves[day] = tuple(curve)

    points = []
    target_open, target_close = _utc(request.target.opens_at), _utc(request.target.closes_at)
    intervals = (target_close - target_open) // OHLCV_INTERVAL
    for index in range(1, intervals + 1):
        boundary = target_open + index * OHLCV_INTERVAL
        local = boundary.astimezone(ET)
        values, missing, short = [], [], []
        reported = omitted = 0
        for day, session in sessions.items():
            length = (_utc(session.closes_at) - _utc(session.opens_at)) // OHLCV_INTERVAL
            if index > length:
                short.append(day)
            curve = curves[day]
            if curve is None:
                missing.append(day)
                continue
            volume, observed, absent = curve[min(index, length)]
            values.append(volume)
            reported += observed
            omitted += absent
        median = _median(values) if not missing else None
        points.append(BaselinePoint(local.hour*60 + local.minute, median, len(values), 30,
                                    tuple(missing), tuple(short), reported, omitted))
    ready = sum(p.median_volume is not None for p in points)
    quality = "ready" if ready == len(points) else ("partial" if ready else "unavailable")
    reason = (f"{ready} of {len(points)} time boundaries have all 30 prior sessions. "
              "Omitted intervals in certified nonempty sessions contribute no reported volume; "
              "empty, incomplete or uncaptured sessions remain unknown.")
    return PreparedBaseline(request.symbol, request.target.day, 30, basis.provider,
                            basis.volume_basis, target_open, target_close,
                            request.calendar_version, request.definition_version, prepared,
                            _digest({"request_key": request_key, "sources": manifest}),
                            tuple(source_ids), request_key, quality, reason, tuple(points))
