"""Compiled, session-local volume inputs for future continuous indicators.

Compile one validated immutable five-minute dataset into cumulative sums and
returned-bar counts. Evaluate a completed boundary by indexing those sums;
never scan candles on every quote, append overlapping snapshots, or make an
acquisition. The selected-symbol full-prefix adapter remains the independent
comparison oracle. This component is not yet wired into the live engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from .indicator_core import (
    IndicatorResult, calculate_overnight_reported_volume,
    calculate_regular_session_volume,
)
from .observation_overlay import ET, OHLCV_INTERVAL, ObservationOverlayOHLCVCache
from .indicator_inputs import CandleInputBar, CandleInputSnapshot
from .reported_volume import MICROSHARES_PER_SHARE


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Volume evidence requires timezone-aware boundaries")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class CandleVolumeInputs:
    overnight: IndicatorResult
    regular: IndicatorResult


@dataclass(frozen=True, slots=True)
class CumulativeCandleVolume:
    """One source snapshot, with fixed-size prefix tables through session close.

    Build again on an explicitly accepted source replacement or correction.
    Do not combine separate acquisitions, even if their ranges overlap.
    The caller owns the source-selection and actual observation-time policy.
    """
    symbol: str
    session_date: date
    midnight: datetime
    opening: datetime
    closing: datetime
    request_start: datetime | None
    request_end: datetime | None
    received: datetime | None
    source_id: str | None
    prefix_volume: tuple[int, ...]
    prefix_count: tuple[int, ...]
    provider: str = "Schwab"
    volume_scale: int = 1

    @classmethod
    def from_cache(
        cls, *, symbol: str, session_date: date, session_open: datetime,
        session_close: datetime, cache: ObservationOverlayOHLCVCache | None,
    ) -> CumulativeCandleVolume:
        if cache is not None and (not isinstance(cache, ObservationOverlayOHLCVCache)
                                  or cache.symbol != symbol or cache.session_date != session_date):
            raise ValueError("Candle dataset does not match the symbol and session")
        return cls._compile(symbol=symbol, session_date=session_date, session_open=session_open,
                            session_close=session_close,
                            candles=cache.candles if cache is not None else (),
                            request_start=_utc(cache.request_start_et) if cache is not None else None,
                            request_end=_utc(cache.request_end_et) if cache is not None else None,
                            received=_utc(cache.acquired_at_utc) if cache is not None else None,
                            source_id=(f"{cache.provider}:{cache.symbol}:{cache.session_date}:{cache.source_payload_sha256}"
                                       if cache is not None else None), provider="Schwab")

    @classmethod
    def from_input(cls, *, symbol: str, session_date: date, session_open: datetime,
                   session_close: datetime, snapshot: CandleInputSnapshot | None):
        """Compile a normalized adapter snapshot using the same prefix arithmetic."""
        if snapshot is not None and (not isinstance(snapshot, CandleInputSnapshot)
                                     or snapshot.symbol != symbol or snapshot.session_date != session_date):
            raise ValueError("Candle input does not match the symbol and session")
        return cls._compile(symbol=symbol, session_date=session_date, session_open=session_open,
                            session_close=session_close,
                            candles=snapshot.candles if snapshot is not None else (),
                            request_start=snapshot.covered_start_utc if snapshot is not None else None,
                            request_end=snapshot.covered_end_utc if snapshot is not None else None,
                            received=snapshot.received_at_utc if snapshot is not None else None,
                            source_id=snapshot.source_id if snapshot is not None else None,
                            provider=snapshot.basis.provider if snapshot is not None else "")

    @classmethod
    def _compile(cls, *, symbol, session_date, session_open, session_close,
                 candles, request_start, request_end, received, source_id, provider):
        opening, closing = _utc(session_open), _utc(session_close)
        midnight = datetime.combine(session_date, time.min, ET).astimezone(timezone.utc)
        if (not symbol or not isinstance(symbol, str) or symbol != symbol.strip().upper()
                or not midnight < opening < closing
                or opening.astimezone(ET).date() != session_date
                or closing.astimezone(ET).date() != session_date
                or any(t.second or t.microsecond or t.minute % 5 for t in (opening, closing))):
            raise ValueError("Canonical symbol and matching aligned session bounds required")
        size = (closing - midnight) // OHLCV_INTERVAL
        volumes = [0] * (size + 1)
        counts = [0] * (size + 1)
        volume_scale = (MICROSHARES_PER_SHARE if any(isinstance(c, CandleInputBar) for c in candles)
                        else 1)
        for candle in candles:
            start = _utc(candle.start_et)
            if midnight <= start < closing:
                index = (start - midnight) // OHLCV_INTERVAL + 1
                volumes[index] = (candle.volume_micros if isinstance(candle, CandleInputBar)
                                  else candle.volume * volume_scale)
                counts[index] = 1
        for index in range(1, size + 1):
            volumes[index] += volumes[index - 1]
            counts[index] += counts[index - 1]
        return cls(symbol, session_date, midnight, opening, closing,
                   request_start, request_end, received, source_id,
                   tuple(volumes), tuple(counts), provider, volume_scale)

    def _index(self, instant: datetime) -> int:
        return max(0, min(len(self.prefix_volume) - 1,
                          (instant - self.midnight) // OHLCV_INTERVAL))

    def evaluate(self, *, at: datetime, live_mode: bool = False) -> CandleVolumeInputs:
        """Evaluate at an explicit cutoff; historical receipt modeling is unchanged."""
        cutoff = _utc(at)

        def overnight(status, reason, value=None, through=None):
            return calculate_overnight_reported_volume(
                value, through_utc=through, status=status, reason=reason,
                volume_scale=self.volume_scale,
            )

        def regular(status, reason, total=None, preopen=None, through=None):
            return calculate_regular_session_volume(
                total, preopen, through_utc=through, status=status, reason=reason,
                volume_scale=self.volume_scale,
            )

        if cutoff.astimezone(ET).date() != self.session_date:
            return CandleVolumeInputs(
                overnight("unavailable", "A valid matching session schedule and evaluation date are required."),
                regular("unavailable", "Evaluation date does not match the selected session."),
            )

        opening_index = self._index(self.opening)
        expected_regular = max(0, self._index(min(cutoff, self.closing)) - opening_index)
        # A missing source is distinct from an acquired empty source. The
        # historical model still caps supported bars at the source receipt.
        available = self.received is not None and (not live_mode or self.received <= cutoff)
        supported_index = self._index(min(cutoff, self.closing, self.received, self.request_end)) if available else 0

        if self.received is None:
            ov = overnight("waiting", "Waiting for matching preopen five-minute candle evidence.")
        elif not available:
            ov = overnight("waiting", "The preopen candle dataset had not been received by the evaluation time.")
        elif self.request_start > self.midnight:
            ov = overnight("unavailable", "The request starts after midnight ET; the overnight opening prefix is unknown.")
        else:
            count = min(supported_index, opening_index)
            through = self.midnight + count * OHLCV_INTERVAL
            returned = self.prefix_count[count]
            full = count == opening_index
            regular_visible = (supported_index > opening_index
                               and self.prefix_count[supported_index] > self.prefix_count[opening_index])
            if not count:
                ov = overnight("waiting", "Waiting for the first supported completed preopen interval.")
            elif not returned and not (full and regular_visible):
                ov = overnight("waiting", "No returned completed preopen candle or eligible regular-session evidence establishes reported overnight volume.")
            else:
                reason = f"Sum of returned completed midnight-to-opening {self.provider} five-minute candle volumes."
                omitted = count - returned
                if omitted:
                    reason += f" {omitted} omitted preopen interval(s) in the supported range contribute no reported volume under the sparse-candle policy."
                if not returned:
                    reason += " Full preopen request coverage and a visible regular-session candle support zero reported overnight volume; exact zero trading is not established."
                if not full:
                    reason += " Partial accumulation through the supported boundary; full overnight volume is not yet established."
                ov = overnight("ready" if full else "partial", reason, self.prefix_volume[count], through)

        if cutoff < self.opening:
            rv = regular("waiting", "The regular session has not opened.")
        elif self.received is None:
            rv = regular("waiting", "Waiting for a completed five-minute bar dataset.")
        elif not available:
            rv = regular("waiting", "The completed-bar dataset had not been received by the evaluation time.")
        elif self.request_start > self.opening:
            rv = regular("unavailable", "The OHLCV request starts after the regular open; cumulative volume is unknown.")
        else:
            supported = max(0, supported_index - opening_index)
            returned = (self.prefix_count[supported_index] - self.prefix_count[opening_index]
                        if supported else 0)
            if not returned:
                rv = regular("waiting", "Waiting for the first returned completed regular-session bar; an empty session is not established zero volume.")
            else:
                omitted = supported - returned
                tail = expected_regular - supported
                reason = "Volume from returned completed regular-session bars."
                if omitted:
                    reason += f" {omitted} omitted five-minute interval(s) within the acquired range contribute no reported volume under the {self.provider} sparse-bar policy."
                if tail:
                    reason += f" Latest {tail} completed five-minute interval(s) are outside the supported acquisition boundary."
                through = self.opening + supported * OHLCV_INTERVAL
                rv = regular("partial" if tail else "ready", reason,
                             self.prefix_volume[supported_index], self.prefix_volume[opening_index], through)
        return CandleVolumeInputs(ov, rv)
