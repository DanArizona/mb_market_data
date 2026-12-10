"""Offline Massive minute adapter. No networking, credentials or scheduler.

Retain original frames and exact microshares. REST replacements and stream
revisions are keyed by interval start. Coverage is certified externally;
neither an arriving bar nor a silent stream certifies an interval.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import re

from .indicator_inputs import CandleBasis, CandleInputBar, CandleInputSnapshot
from .reported_volume import MICROSHARES_PER_SHARE
from .observation_overlay import ET, OverlayCandle

UTC = timezone.utc
MINUTE = timedelta(minutes=1)
FIVE = timedelta(minutes=5)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MICROS = MICROSHARES_PER_SHARE
# Candidate, not live-qualified equivalence between the two transports.
MASSIVE_CANDLE_BASIS = CandleBasis("Massive", "massive_am_rest_decimal_unadjusted_5m_candidate_v1")


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Aware receipt and coverage timestamps required")
    return value.astimezone(UTC)


def _symbol(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,19}", value)
            or ".." in value):
        raise ValueError("Exact canonical ticker required")
    return value


def _aligned(value, minutes=1):
    value = _utc(value)
    local = value.astimezone(ET)
    if local.second or local.microsecond or local.minute % minutes:
        raise ValueError("Unaligned interval boundary")
    return value


def _millis(value):
    if type(value) is not int:
        raise ValueError("Unix milliseconds must be an integer")
    return EPOCH + timedelta(milliseconds=value)


def _decimal(value):
    # Raw JSON is decoded with parse_float=Decimal. Never round a Python float
    # back into purportedly exact source data.
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Exact finite decimal required")
    try:
        result = Decimal(value)
    except ArithmeticError as error:
        raise ValueError("Invalid decimal") from error
    if not result.is_finite():
        raise ValueError("Nonfinite numeric field")
    return result


def _microshares(value):
    d = _decimal(value)
    if d < 0:
        raise ValueError("Negative volume")
    numerator, denominator = d.as_integer_ratio()
    micros, remainder = divmod(numerator * MICROS, denominator)
    if remainder:
        raise ValueError("Volume exceeds supported six-decimal precision")
    return micros


def _shares(micros):
    whole, fraction = divmod(micros, MICROS)
    return Decimal(f"{whole}.{fraction:06d}")


def _decode(raw):
    if not isinstance(raw, bytes):
        raise TypeError("Retain raw JSON bytes, not already-rounded dictionaries")
    return json.loads(raw, parse_float=Decimal, parse_constant=_decimal)


@dataclass(frozen=True, slots=True)
class NativeBar:
    symbol: str
    start_utc: datetime
    interval_minutes: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_micros: int

    def __post_init__(self):
        _symbol(self.symbol)
        if self.interval_minutes not in (1, 5):
            raise ValueError("Only native minute and derived five-minute bars supported")
        object.__setattr__(self, "start_utc", _aligned(self.start_utc, self.interval_minutes))
        if (type(self.volume_micros) is not int or self.volume_micros < 0
                or any(not isinstance(p, Decimal) or not p.is_finite() or p <= 0
                       for p in (self.open, self.high, self.low, self.close))
                or self.high < max(self.open, self.low, self.close)
                or self.low > min(self.open, self.high, self.close)):
            raise ValueError("Invalid OHLCV fields")

    @property
    def end_utc(self):
        return self.start_utc + self.interval_minutes * MINUTE

    @property
    def volume(self):
        return _shares(self.volume_micros)


def _bar(row, symbol, start, volume):
    return NativeBar(_symbol(symbol), _millis(start), 1,
                     *(_decimal(row[key]) for key in ("o", "h", "l", "c")),
                     _microshares(volume))


@dataclass(frozen=True, slots=True)
class MinuteBatch:
    transport: str
    received_at_utc: datetime
    raw: bytes
    bars: tuple[NativeBar, ...]
    # Only a completed, verified REST request has replacement-range semantics.
    rest_symbol: str | None = None
    rest_start_utc: datetime | None = None
    rest_end_utc: datetime | None = None

    @property
    def payload_sha256(self):
        return hashlib.sha256(self.raw).hexdigest()


def parse_websocket_frame(raw: bytes, *, received_at: datetime) -> MinuteBatch:
    """Parse an AM subscription frame in original arrival order.

    Retain provisional messages; they do not establish coverage or completion.
    Require the precise decimal field rather than fall back to integer v.
    """
    receipt = _utc(received_at)
    rows = _decode(raw)
    if not isinstance(rows, list):
        raise ValueError("Expected WebSocket event array")
    bars = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid WebSocket event")
        if row.get("ev") == "status":
            continue  # Raw status retained; no coverage inferred.
        if row.get("ev") != "AM" or not isinstance(row.get("dv"), str):
            raise ValueError("Expected AM with exact decimal volume dv")
        bar = _bar(row, row["sym"], row["s"], row["dv"])
        if _millis(row["e"]) != bar.end_utc or bar.start_utc > receipt:
            raise ValueError("Invalid minute window or future bar")
        bars.append(bar)
    return MinuteBatch("AM", receipt, raw, tuple(bars))


def parse_rest_snapshot(raw: bytes, *, symbol: str, requested_start: datetime,
                        requested_end: datetime, received_at: datetime, limit: int) -> MinuteBatch:
    """Parse one completed unadjusted 1/minute REST response.

    Caller must verify HTTP success and exact request identity (including
    inclusive 'to' = requested_end minus 1 ms). Use a per-day request large
    enough for every possible minute. Reject partial pagination rather than
    certify a truncated response. No HTTP requests are issued here.
    """
    start, end = _aligned(requested_start), _aligned(requested_end)
    if start.astimezone(ET).date() != end.astimezone(ET).date():
        raise ValueError("Single-day REST snapshot required")
    return parse_rest_range(raw, symbol=symbol, requested_start=start,
                            requested_end=end, received_at=received_at, limit=limit)


def parse_rest_range(raw: bytes, *, symbol: str, requested_start: datetime,
                     requested_end: datetime, received_at: datetime, limit: int) -> MinuteBatch:
    """Validate a complete multi-day unadjusted one-minute REST request.

    Its original raw bytes and actual request boundaries remain intact.
    Bound elapsed wall-clock minutes, including closed days, by the limit.
    Caller verifies HTTP identity/success. Never follow partial pagination.
    """
    symbol = _symbol(symbol)
    start, end, receipt = _aligned(requested_start), _aligned(requested_end), _utc(received_at)
    if (not start < end <= receipt or type(limit) is not int
            or not (end-start)//MINUTE <= limit <= 50_000):
        raise ValueError("Invalid completed REST request window or insufficient limit")
    payload = _decode(raw)
    if (not isinstance(payload, dict) or payload.get("ticker") != symbol
            or payload.get("status") != "OK" or payload.get("adjusted") is not False
            or payload.get("next_url")):
        raise ValueError("Expected complete matching unadjusted REST response")
    rows = payload.get("results", [])
    count = payload.get("resultsCount")
    if not isinstance(rows, list) or type(count) is not int or count != len(rows):
        raise ValueError("REST result count mismatch")
    bars = []
    for row in rows:
        if not isinstance(row, dict) or isinstance(row.get("v"), str):
            raise ValueError("Invalid REST minute result")
        bar = _bar(row, symbol, row["t"], row["v"])
        if (not start <= bar.start_utc or bar.end_utc > end
                or (bars and bar.start_utc <= bars[-1].start_utc)):
            raise ValueError("REST bars outside requested range, unordered or duplicated")
        bars.append(bar)
    return MinuteBatch("REST", receipt, raw, tuple(bars), symbol, start, end)


@dataclass(frozen=True, slots=True)
class CertifiedCoverage:
    """External coverage proof, not an inferred gap-free stream.

    proof_sha256 names retained evidence that a collector must supply.
    The offline adapter checks its shape and identity, not network continuity.
    """
    symbol: str
    day: date
    start_utc: datetime
    end_utc: datetime
    certified_at_utc: datetime
    proof_sha256: str

    def __post_init__(self):
        _symbol(self.symbol)
        start, end, receipt = _aligned(self.start_utc, 5), _aligned(self.end_utc, 5), _utc(self.certified_at_utc)
        if (type(self.day) is not date or not start < end <= receipt
                or any(t.astimezone(ET).date() != self.day for t in (start, end))
                or not isinstance(self.proof_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.proof_sha256)):
            raise ValueError("Matching completed certified range and proof required")
        object.__setattr__(self, "start_utc", start)
        object.__setattr__(self, "end_utc", end)
        object.__setattr__(self, "certified_at_utc", receipt)


@dataclass(frozen=True, slots=True)
class FiveMinuteEvidence:
    coverage: CertifiedCoverage
    received_at_utc: datetime
    manifest: bytes
    bars: tuple[NativeBar, ...]

    def to_indicator_input(self) -> CandleInputSnapshot:
        """Supply exact microshares to the common indicator calculation path."""
        c = self.coverage
        candles = tuple(CandleInputBar(b.symbol, b.start_utc.astimezone(ET),
                                      float(b.open), float(b.high), float(b.low), float(b.close),
                                      b.volume_micros) for b in self.bars)
        return CandleInputSnapshot(MASSIVE_CANDLE_BASIS, c.symbol, c.day, c.start_utc,
                                   c.end_utc, self.received_at_utc,
                                   hashlib.sha256(self.manifest).hexdigest(), candles)

    def to_whole_share_input(self) -> CandleInputSnapshot:
        """Temporary lossless bridge. Reject fractional volume, never round it.

        Retained for previous integral-only consumers. Use to_indicator_input
        for the normal fractional-capable computation path.
        """
        if any(bar.volume_micros % MICROS for bar in self.bars):
            raise ValueError("Fractional indicator volume support is required")
        c = self.coverage
        candles = tuple(OverlayCandle(b.symbol, b.start_utc.astimezone(ET),
                                     float(b.open), float(b.high), float(b.low), float(b.close),
                                     b.volume_micros // MICROS) for b in self.bars)
        return CandleInputSnapshot(MASSIVE_CANDLE_BASIS, c.symbol, c.day, c.start_utc,
                                   c.end_utc, self.received_at_utc,
                                   hashlib.sha256(self.manifest).hexdigest(), candles)


class MinuteLedger:
    """One symbol/day in-memory revision reducer; raw frames retained.

    Input order is actual receipt order, not event-time order. Equal receipts
    preserve caller arrival order. Rebuild by replaying retained batches for
    earlier cutoffs. The live collector and durable log are separate work.
    """
    def __init__(self, symbol: str, day: date):
        self.symbol = _symbol(symbol)
        if type(day) is not date:
            raise ValueError("Session day required")
        self.day = day
        self._batches: list[MinuteBatch] = []
        self._latest: dict[datetime, NativeBar] = {}

    @property
    def batches(self):
        return tuple(self._batches)

    @property
    def minute_bars(self):
        return tuple(self._latest[t] for t in sorted(self._latest))

    def apply(self, batch: MinuteBatch):
        if not isinstance(batch, MinuteBatch) or batch.transport not in ("AM", "REST"):
            raise TypeError("Parsed minute batch required")
        receipt = _utc(batch.received_at_utc)
        if self._batches and receipt < self._batches[-1].received_at_utc:
            raise ValueError("Receipt order moved backwards; rebuild instead")
        relevant = tuple(b for b in batch.bars if b.symbol == self.symbol
                         and b.start_utc.astimezone(ET).date() == self.day)
        if batch.transport == "REST":
            if (batch.rest_symbol != self.symbol
                    or batch.rest_start_utc.astimezone(ET).date() != self.day
                    or batch.rest_end_utc.astimezone(ET).date() != self.day
                    or len(relevant) != len(batch.bars)):
                raise ValueError("REST snapshot identity differs from ledger")
            # A complete replacement can remove a formerly returned bar.
            for key in tuple(self._latest):
                if batch.rest_start_utc <= key < batch.rest_end_utc:
                    del self._latest[key]
        for bar in relevant:
            self._latest[bar.start_utc] = bar
        self._batches.append(batch)

    def apply_rest_range_for_session(self, batch: MinuteBatch, *, start: datetime, end: datetime):
        """Project a validated full-range REST batch onto one fresh day ledger.

        Retain the real range request and raw digest; never invent a separate
        per-day HTTP response. Only the explicitly covered session is selected.
        Not a revision/recovery mechanism for an already-populated ledger.
        """
        start, end = _aligned(start, 5), _aligned(end, 5)
        if (self._batches or not isinstance(batch, MinuteBatch) or batch.transport != "REST"
                or batch.rest_symbol != self.symbol
                or not batch.rest_start_utc <= start < end <= batch.rest_end_utc
                or end > batch.received_at_utc
                or any(t.astimezone(ET).date() != self.day for t in (start, end))):
            raise ValueError("Complete matching REST range and fresh session ledger required")
        for bar in batch.bars:
            if start <= bar.start_utc and bar.end_utc <= end:
                if bar.symbol != self.symbol or bar.interval_minutes != 1:
                    raise ValueError("Unexpected projected bar identity")
                self._latest[bar.start_utc] = bar
        self._batches.append(batch)

    def five_minute_evidence(self, coverage: CertifiedCoverage, *, observed_at: datetime):
        if (not isinstance(coverage, CertifiedCoverage) or coverage.symbol != self.symbol
                or coverage.day != self.day):
            raise ValueError("Explicit matching coverage certificate required")
        at = _utc(observed_at)
        receipt = max(coverage.certified_at_utc,
                      self._batches[-1].received_at_utc if self._batches else coverage.certified_at_utc)
        if receipt > at:
            raise ValueError("Cannot use evidence before receipt or coverage certification")
        groups = {}
        for b in self.minute_bars:
            if coverage.start_utc <= b.start_utc and b.end_utc <= coverage.end_utc:
                start = b.start_utc - timedelta(minutes=b.start_utc.minute % 5)
                groups.setdefault(start, []).append(b)
        bars = tuple(NativeBar(self.symbol, start, 5, items[0].open,
                               max(b.high for b in items), min(b.low for b in items),
                               items[-1].close, sum(b.volume_micros for b in items))
                     for start, items in sorted(groups.items()))
        manifest = json.dumps({
            "basis": MASSIVE_CANDLE_BASIS.volume_basis, "symbol": self.symbol,
            "day": str(self.day), "start": coverage.start_utc.isoformat(),
            "end": coverage.end_utc.isoformat(), "certified_at": coverage.certified_at_utc.isoformat(),
            "coverage_proof_sha256": coverage.proof_sha256,
            "batches": [{"transport": b.transport, "received_at": b.received_at_utc.isoformat(),
                         "sha256": b.payload_sha256, "rest_symbol": b.rest_symbol,
                         "rest_start": b.rest_start_utc.isoformat() if b.rest_start_utc else None,
                         "rest_end": b.rest_end_utc.isoformat() if b.rest_end_utc else None}
                        for b in self._batches],
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return FiveMinuteEvidence(coverage, receipt, manifest, bars)
