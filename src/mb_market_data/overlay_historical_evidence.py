"""Read-only historical evidence from the retained one-minute experiment bundles.

Derived five-minute bars contain only returned one-minute OHLCV. Missing
minutes/buckets remain missing; the original bytes and acquisition clock
remain provenance. Retrospective halt lines are separate from daily receipts.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from .observation_overlay import (
    ET, OverlayCandle, ObservationOverlayOHLCVCache, OverlayHistoricalHaltAnchor,
    HISTORICAL_REGULAR_CACHE_VERSION, HISTORICAL_REGULAR_SOURCE, HISTORICAL_MINUTE_SOURCE,
)
from .history_stats import HistoryStore, SessionSpec, PROVIDER, VOLUME_BASIS
from .overlay_live_ohlcv import LiveOHLCVReader
from .observation_overlay_acquisition import _epoch_ms_to_et, _number, _volume
from .overlay_halts import (
    OverlayHaltInterval, load_daily_nasdaq_halt_events, parse_overlay_halt_intervals,
)

MINUTE = timedelta(minutes=1)
FIVE = timedelta(minutes=5)
SOURCE = HISTORICAL_MINUTE_SOURCE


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
    candle_source: str = "missing"
    coverage_status: str = "unacquired"


class HistoricalEvidenceReader:
    """Select exact symbol/date evidence, with a single shared Nasdaq archive.

    No cache is copied or written; no provider access. Ambiguous archival
    snapshots are rejected, not arbitrarily selected by filename order.
    """
    def __init__(self, root, *, session_date, opens, closes, daily_events_path=None,
                 market_data_root=None, live_ohlcv_root=None):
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
        self.history = HistoryStore(market_data_root) if market_data_root is not None else None
        self.live = (LiveOHLCVReader(live_ohlcv_root, session_date=self.day)
                     if live_ohlcv_root is not None else None)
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

    def _shared_native(self, symbol):
        """Reuse the history catalog's exact raw/normalized verification.

        Its regular-only session slice is not extended-hours evidence.
        No baseline is prepared, recomputed or written by this lookup.
        """
        store = self.history
        if store is None or not store.database_path.is_file():
            return None
        session = SessionSpec(self.day,self.opens,self.closes)
        with store._connect() as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            row = db.execute("""
                SELECT source_id, acquired_at_utc FROM history_sessions
                WHERE symbol=? AND provider=? AND volume_basis=? AND session_date=?
                ORDER BY acquired_at_utc DESC, source_id DESC LIMIT 1
                """, (symbol,PROVIDER,VOLUME_BASIS,str(self.day))).fetchone()
            if row is None:
                return None
            source = store._read_source(db,row["source_id"])
            manifest = source["manifest"]
            if (manifest["symbol"]!=symbol or manifest["provider"]!=PROVIDER
                    or manifest["volume_basis"]!=VOLUME_BASIS
                    or _time(manifest["acquired_at_utc"])!=_time(row["acquired_at_utc"])
                    or source["sessions"].get(self.day)!=session):
                raise ValueError("Shared native history session/identity mismatch")
            bars = tuple(bar for start,bar in sorted(source["bars"].items())
                         if self.opens<=start and bar.end_et<=self.closes)
            return ObservationOverlayOHLCVCache(
                symbol=symbol,session_date=self.day,provider=PROVIDER,
                source=HISTORICAL_REGULAR_SOURCE,
                acquired_at_utc=_time(manifest["acquired_at_utc"]),
                request_start_et=self.opens,request_end_et=self.closes,
                source_payload_sha256=manifest["raw_sha256"],candles=bars,
                extended_hours=False,cache_version=HISTORICAL_REGULAR_CACHE_VERSION,
            )

    def _saved_live(self, symbol):
        if self.live is None:
            return None
        # The original reader's exact-day receipt cutoff remains intact.
        # A completed historical session can inspect every same-day receipt.
        last_in_day = self.start+timedelta(days=1)-timedelta(microseconds=1)
        cache = self.live.latest(symbol,now=last_in_day)
        if cache is None:
            return None
        # Exclude any bars outside the dated close (including early closes).
        # Keep the actual acquisition/request timestamps in the source cache.
        return replace(cache,candles=tuple(b for b in cache.candles if b.end_et<=self.closes))

    def _choose_native(self, symbol):
        """Choose a single source; never splice differing OHLCV generations."""
        live = self._saved_live(symbol)
        full_live = (live is not None and live.request_start_et<=self.opens
                     and live.request_end_et>=self.closes)
        if full_live and live.candles:
            return live,"saved_live_5m","regular_request_complete"
        shared = self._shared_native(symbol)
        if shared is not None and shared.candles:
            return shared,"shared_native_5m","regular_request_complete"
        if live is not None and live.candles:
            return live,"saved_live_5m","partial_request"
        if shared is not None:
            return shared,"shared_native_5m","empty_response"
        if live is not None:
            return live,"saved_live_5m","empty_response" if full_live else "partial_request"
        return None,"missing","unacquired"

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
        source_kind = "historical_1m" if cache is not None else "missing"
        coverage = "regular_request_complete" if bars else "empty_response" if cache is not None else "unacquired"
        empty_minute = cache is not None and not bars
        if not bars:
            native, kind, status = self._choose_native(symbol)
            if native is not None and (native.candles or cache is None):
                cache,source_kind,coverage = native,kind,status

        if source_kind == "historical_1m":
            note = (f"{len(bars)} returned one-minute bars aggregated to five minutes; acquired "
                    f"{cache.acquired_at_utc.astimezone(ET):%Y-%m-%d %H:%M:%S} ET.")
        elif source_kind == "shared_native_5m":
            note = (f"Shared history: {len(cache.candles)} native five-minute bars; "
                    "regular-session request only (premarket not included); acquired "
                    f"{cache.acquired_at_utc.astimezone(ET):%Y-%m-%d %H:%M:%S} ET.")
        elif source_kind == "saved_live_5m":
            note = (f"Saved live cache: {len(cache.candles)} native five-minute bars; "
                    f"request cutoff {cache.request_end_et:%H:%M:%S} ET; acquired "
                    f"{cache.acquired_at_utc.astimezone(ET):%Y-%m-%d %H:%M:%S} ET.")
        else:
            note = "No matching saved OHLCV evidence; quotes only."
        if empty_minute and source_kind!="historical_1m":
            note += " Retained one-minute response was empty; native evidence used."
        if coverage=="partial_request":
            note += " PARTIAL REQUEST: saved live cache does not cover the full regular session."
        elif coverage=="empty_response":
            note += " Saved response contains no eligible candles; not an unacquired session."
        elif coverage=="regular_request_complete":
            note += " Full regular-session request scope; absent bars remain absent."
        if completed and not bars:
            note += " No one-minute source for candle-based halt-price anchors."
        note += (" Nasdaq historical archive + genuine daily receipts."
                 if self.archive is not None else " No Nasdaq archive; saved daily receipts only.")
        return HistoricalSymbolEvidence(cache,daily,completed,anchors,note,source_kind,coverage)
