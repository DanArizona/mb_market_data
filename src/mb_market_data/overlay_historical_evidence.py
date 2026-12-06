"""Read-only historical evidence from the retained one-minute experiment bundles.

Derived five-minute bars contain only returned one-minute OHLCV. Missing
minutes/buckets remain missing; the original bytes and acquisition clock
remain provenance. Retrospective halt lines are separate from daily receipts.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from .observation_overlay import (
    ET, OverlayCandle, ObservationOverlayOHLCVCache, OverlayHistoricalHaltAnchor,
)
from .observation_overlay_acquisition import _epoch_ms_to_et, _number, _volume
from .overlay_halts import (
    OverlayHaltInterval, load_daily_nasdaq_halt_events, parse_overlay_halt_intervals,
)

MINUTE = timedelta(minutes=1)
FIVE = timedelta(minutes=5)
SOURCE = "Schwab historical 1-minute OHLCV aggregated to 5 minutes"


def _time(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Historical evidence time must be timezone-aware")
    return result.astimezone(ET)


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _symbol(value):
    result = value.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,19}", result) or ".." in result:
        raise ValueError("Invalid historical evidence symbol")
    return result


def _read_bundle(root, folder, kind, symbol, day, names):
    folder = folder.resolve()
    if not folder.is_relative_to(root):
        raise ValueError("Historical bundle is outside the evidence root")
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("kind"), manifest.get("symbol"), manifest.get("session_date")) != (
        kind, symbol, str(day)
    ):
        raise ValueError("Historical bundle identity mismatch")
    files = {}
    for name in names:
        raw = (folder / name).read_bytes()
        if manifest["sha256"][name] != _hash(raw):
            raise ValueError("Historical bundle SHA-256 mismatch")
        files[name] = raw
    return manifest, files


@dataclass(frozen=True, slots=True)
class MinuteBar:
    start_et: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


def minute_bars(payload, symbol, start, stop):
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("Historical response symbol mismatch")
    if not isinstance(payload.get("candles"), list):
        raise ValueError("Historical response missing candle array")
    bars = {}
    for raw in payload["candles"]:
        when = _epoch_ms_to_et(raw.get("datetime"))
        if not start <= when < stop:
            continue  # Schwab may return outside the requested bounds.
        if when.second or when.microsecond or when in bars:
            raise ValueError("Duplicate or unaligned one-minute bar")
        o, h, l, c = (_number(raw, key) for key in ("open","high","low","close"))
        if min(o,h,l,c) <= 0 or not l <= min(o,c) <= max(o,c) <= h:
            raise ValueError("Invalid historical OHLC")
        bars[when] = MinuteBar(when,o,h,l,c,_volume(raw))
    return tuple(bars[key] for key in sorted(bars))


def aggregate_five(symbol, bars):
    """Aggregate only nonempty five-minute buckets in timestamp order."""
    buckets = {}
    for bar in bars:
        start = bar.start_et.replace(minute=bar.start_et.minute // 5 * 5)
        buckets.setdefault(start, []).append(bar)
    return tuple(OverlayCandle(symbol, start, rows[0].open,
                max(b.high for b in rows), min(b.low for b in rows),
                rows[-1].close, sum(b.volume for b in rows))
                for start, rows in sorted(buckets.items()))


def candidate_anchor(interval, bars, close):
    """Latest eligible positive-volume minute; do not assume a missing trade."""
    start, end = interval.start_et, interval.end_et
    cutoff = min(end or close, close)
    # A contradictory positive-volume minute fully inside the reported halt
    # prevents a candle-only reconstruction. Real quote evidence can still win.
    if any(start <= b.start_et and b.start_et+MINUTE <= cutoff and b.volume>0 for b in bars):
        return None
    previous = None
    for bar in bars:
        if bar.volume <= 0:
            continue
        bar_end = bar.start_et+MINUTE
        if bar_end <= start:
            previous = bar
        elif (bar.start_et < start < bar_end and end is not None
              and bar_end <= end and bar_end <= close):
            return OverlayHistoricalHaltAnchor(start,bar.start_et,bar.close,"halt-start minute")
        elif bar.start_et >= start:
            break
    if previous is not None:
        return OverlayHistoricalHaltAnchor(start,previous.start_et,previous.close,"earlier available minute")
    return None


@dataclass(frozen=True, slots=True)
class HistoricalSymbolEvidence:
    cache: ObservationOverlayOHLCVCache | None
    daily_intervals: tuple[OverlayHaltInterval, ...]
    completed_intervals: tuple[OverlayHaltInterval, ...]
    anchors: tuple[OverlayHistoricalHaltAnchor, ...]
    note: str


class HistoricalEvidenceReader:
    """Select exact symbol/date evidence, with a single shared Nasdaq archive.

    No cache is copied or written; no provider access. Ambiguous archival
    snapshots are rejected, not arbitrarily selected by filename order.
    """
    def __init__(self, root, *, session_date, opens, closes, daily_events_path=None):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise ValueError("Historical evidence root does not exist")
        self.day = session_date
        self.opens, self.closes = opens.astimezone(ET), closes.astimezone(ET)
        if (self.opens.date()!=self.day or self.closes.date()!=self.day
                or not self.opens < self.closes
                or self.closes.minute % 5 or self.closes.second or self.closes.microsecond):
            raise ValueError("Invalid dated historical session bounds")
        self.start = self.opens.replace(hour=0,minute=0,second=0,microsecond=0)
        self.daily = Path(daily_events_path) if daily_events_path else None
        manifests = sorted(self.root.glob(f"{self.day}-*/nasdaq/manifest.json"))
        if len(manifests)>1:
            raise ValueError("Multiple same-day Nasdaq archives; use one unambiguous evidence root")
        self.archive = None
        if manifests:
            folder = manifests[0].parent
            origin = _symbol(folder.parent.name[len(str(self.day))+1:])
            meta, files = _read_bundle(self.root,folder,"nasdaq-historical-v1",origin,self.day,
                                       ("raw.xml","normalized.json"))
            records = json.loads(files["normalized.json"])
            if (not isinstance(records,list) or len(records)!=meta["records"]
                    or _time(meta["retrieved_at_et"])<self.closes):
                raise ValueError("Historical Nasdaq archive is not a completed-session snapshot")
            # Retain exactly the hash-verified bytes, rather than re-reading
            # a file that may have changed since manifest validation.
            self.archive = files["normalized.json"]

    def for_symbol(self, symbol):
        symbol = _symbol(symbol)
        daily = (load_daily_nasdaq_halt_events(self.daily,symbol=symbol,session_date=self.day)
                 if self.daily is not None else ())
        archive = (parse_overlay_halt_intervals(json.loads(self.archive),symbol=symbol,session_date=self.day)
                   if self.archive is not None else ())
        by_start = {h.start_et:h for h in daily}
        if len(by_start)!=len(daily) or len({h.start_et for h in archive})!=len(archive):
            raise ValueError("Ambiguous same-start Nasdaq episodes")
        for halt in archive:
            # Prefer the retrospective endpoint, but retain daily evidence
            # if the archival endpoint is blank. Daily receipts are untouched.
            old = by_start.get(halt.start_et)
            if halt.end_et is None and old is not None and old.end_et is not None:
                continue
            by_start[halt.start_et] = halt
        completed = tuple(h for _,h in sorted(by_start.items()) if h.start_et < self.closes)
        folder = self.root / f"{self.day}-{symbol}" / "minute"
        cache = None
        bars = ()
        if folder.exists():
            meta, files = _read_bundle(self.root,folder,"schwab-price-history-1m-v1",symbol,self.day,
                                      ("price_history_raw.json",))
            received = _time(meta["response_received_utc"])
            sent = _time(meta["request_started_utc"])
            if (meta.get("frequency_minutes_requested")!=1 or meta.get("extended_hours") is not True
                    or _time(meta["request_start_et"])!=self.start
                    or _time(meta["request_end_et"])!=self.closes
                    or not self.closes <= sent <= received
                    or meta.get("http_status")!=200):
                raise ValueError("Historical minute bundle request or receipt mismatch")
            raw = files["price_history_raw.json"]
            bars = minute_bars(json.loads(raw),symbol,self.start,self.closes)
            cache = ObservationOverlayOHLCVCache(
                symbol=symbol,session_date=self.day,provider="Schwab",source=SOURCE,
                acquired_at_utc=received,request_start_et=self.start,request_end_et=self.closes,
                source_payload_sha256=_hash(raw),candles=aggregate_five(symbol,bars),
            )
        anchors = tuple(anchor for interval in completed
                        if (anchor:=candidate_anchor(interval,bars,self.closes)) is not None)
        note = (f"{len(bars)} returned one-minute bars aggregated to five minutes; acquired "
                f"{cache.acquired_at_utc.astimezone(ET):%Y-%m-%d %H:%M:%S} ET."
                if cache is not None else "No matching saved one-minute OHLCV bundle; quotes only.")
        note += (" Nasdaq historical archive + genuine daily receipts."
                 if self.archive is not None else " No Nasdaq archive; saved daily receipts only.")
        return HistoricalSymbolEvidence(cache,daily,completed,anchors,note)
