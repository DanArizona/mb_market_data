"""Provider-neutral input contract for five-minute indicator calculations.

Adapters certify continuous captured coverage independently of bar presence.
An omitted interval in certified coverage contributes no reported volume,
not necessarily no trading. A disconnected or unverified range is not
coverage. Accept legacy whole-share bars or exact integer-microshare bars.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import re

from .observation_overlay import ET, OHLCV_INTERVAL, OverlayCandle
from .reported_volume import publish_microshares


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Indicator input timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class CandleBasis:
    """Exact, versioned provider and volume/adjustment policy identity.

    Changing trade eligibility, fractional-share policy, adjustment or
    aggregation rules requires a different volume_basis identifier.
    """
    provider: str
    volume_basis: str

    def __post_init__(self):
        for name in ("provider", "volume_basis"):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
                raise ValueError("Basis identifiers must be nonblank unambiguous tokens")


SCHWAB_CANDLE_BASIS = CandleBasis("Schwab", "schwab_price_history_5m_as_returned_v1")


@dataclass(frozen=True, slots=True)
class CandleInputBar:
    """Five-minute OHLC and exact volume in millionths of one share."""
    symbol: str
    start_et: datetime
    open: float
    high: float
    low: float
    close: float
    volume_micros: int

    def __post_init__(self):
        if type(self.volume_micros) is not int or self.volume_micros < 0:
            raise ValueError("Exact nonnegative integer microshares required")
        # Reuse existing OHLC/interval validation, not the legacy integer
        # volume field. The source adapter retains original price precision.
        bar = OverlayCandle(self.symbol, self.start_et, self.open, self.high,
                            self.low, self.close, 0)
        for name in ("symbol", "start_et", "open", "high", "low", "close"):
            object.__setattr__(self, name, getattr(bar, name))

    @property
    def end_et(self):
        return self.start_et + OHLCV_INTERVAL

    @property
    def available_at_utc(self):
        return self.end_et.astimezone(timezone.utc)

    @property
    def volume(self):
        """Checked numeric display projection; arithmetic uses volume_micros."""
        result = publish_microshares(self.volume_micros)
        if result is None:
            raise ValueError("Candle volume exceeds display precision")
        return result


@dataclass(frozen=True, slots=True)
class CandleInputSnapshot:
    """One immutable replacement, not a delta or a collection request.

    covered_start/end delimit an adapter-certified contiguous range of
    completed intervals (possibly sparse). They are not inferred from the
    first/last returned bar. Receipt is the actual local evidence time;
    caller supplies a no-earlier engine observation boundary.
    The payload digest identifies retained source evidence for this snapshot.
    Adapters must retain an identity-matched manifest with coverage and receipt.
    """
    basis: CandleBasis
    symbol: str
    session_date: date
    covered_start_utc: datetime
    covered_end_utc: datetime
    received_at_utc: datetime
    source_payload_sha256: str
    candles: tuple[OverlayCandle | CandleInputBar, ...]

    def __post_init__(self):
        if not isinstance(self.basis, CandleBasis):
            raise TypeError("Explicit candle basis required")
        if (not isinstance(self.symbol, str)
                or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,19}", self.symbol)
                or ".." in self.symbol or type(self.session_date) is not date):
            raise ValueError("Canonical symbol and session date required")
        start, end, received = map(_utc, (self.covered_start_utc,
                                         self.covered_end_utc, self.received_at_utc))
        if not start < end <= received:
            raise ValueError("Coverage must end no later than actual receipt")
        for boundary in (start, end):
            local = boundary.astimezone(ET)
            if (local.date() != self.session_date or local.second or
                    local.microsecond or local.minute % 5):
                raise ValueError("Coverage must be aligned to the matching ET session date")
        if (not isinstance(self.source_payload_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.source_payload_sha256)):
            raise ValueError("Source evidence SHA-256 required")
        candles = tuple(self.candles)
        previous = None
        for bar in candles:
            if not isinstance(bar, (OverlayCandle, CandleInputBar)) or bar.symbol != self.symbol:
                raise ValueError("Bar identity does not match input symbol")
            bar_start = _utc(bar.start_et)
            if not start <= bar_start or bar_start + OHLCV_INTERVAL > end:
                raise ValueError("Bar outside certified completed coverage")
            if previous is not None and bar_start <= previous:
                raise ValueError("Bars must be unique and ordered by interval start")
            previous = bar_start
        object.__setattr__(self, "covered_start_utc", start)
        object.__setattr__(self, "covered_end_utc", end)
        object.__setattr__(self, "received_at_utc", received)
        object.__setattr__(self, "candles", candles)

    @property
    def source_id(self):
        return (f"{self.basis.provider}:{self.symbol}:{self.session_date}:"
                f"{self.basis.volume_basis}:{self.source_payload_sha256}")



@dataclass(frozen=True, slots=True)
class HistoricalNormalizedCandleView:
    """Read-only chart projection of retained normalized input, never a legacy cache.

    Keeps actual receipt, source digest and integer microshares. The historical
    cursor models completion, not original live receipt. No serialization into
    the Schwab cache format and no use as a live acquisition input.
    """
    snapshot: CandleInputSnapshot

    def __post_init__(self):
        if not isinstance(self.snapshot, CandleInputSnapshot):
            raise TypeError("Normalized snapshot required")
        for bar in self.snapshot.candles:
            if isinstance(bar, CandleInputBar):
                bar.volume  # fail closed rather than round an unpublishable volume

    @property
    def symbol(self):
        return self.snapshot.symbol

    @property
    def session_date(self):
        return self.snapshot.session_date

    @property
    def provider(self):
        return self.snapshot.basis.provider

    @property
    def source(self):
        return self.snapshot.source_id

    @property
    def acquired_at_utc(self):
        return self.snapshot.received_at_utc

    @property
    def request_start_et(self):
        return self.snapshot.covered_start_utc.astimezone(ET)

    @property
    def request_end_et(self):
        return self.snapshot.covered_end_utc.astimezone(ET)

    @property
    def candles(self):
        return self.snapshot.candles

    def visible_candles(self, replay_time_utc):
        cutoff = _utc(replay_time_utc)
        return tuple(b for b in self.candles if b.available_at_utc <= cutoff)
