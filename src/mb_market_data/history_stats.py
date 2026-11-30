"""Dated, source-backed regular-session volume baselines on local disk.

Preparation is deliberately separate from provider access and dashboard reads.
SQLite is a small catalog; exact provider responses and normalized histories
are immutable files beneath the configured market-data root. No method here
starts a client, authenticates, fabricates candles, or removes a symbol's
history when it leaves a roster. Definition v2 sums reported volumes in sparse
nonempty Schwab sessions; fully empty sessions remain unknown.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from collections import OrderedDict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import tempfile
from typing import Any, Mapping

from .observation_overlay import ET, OHLCV_INTERVAL, OverlayCandle
from .observation_overlay_acquisition import (
    ObservationOverlayDataError, _epoch_ms_to_et, _number, _volume,
)

UTC = timezone.utc
PROVIDER = "Schwab"
VOLUME_BASIS = "schwab_price_history_5m_as_returned_v1"
STRICT_DEFINITION_VERSION = 1
DEFINITION_VERSION = 2
SCHEMA_VERSION = 1


class HistoryStoreError(ValueError):
    """History or a prepared reference is inconsistent or unreadable."""


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise HistoryStoreError("History timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _stamp(value: datetime) -> str:
    return _utc(value).isoformat(timespec="microseconds")


def _symbol(value: str) -> str:
    if not isinstance(value, str):
        raise HistoryStoreError("History symbol must be text")
    value = value.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,19}", value) or ".." in value:
        raise HistoryStoreError("Invalid exact history symbol")
    return value


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HistoryStoreError(f"{name} must be nonblank text")
    return value.strip()


def _json(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise HistoryStoreError("History metadata must be finite JSON data") from error


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


@dataclass(frozen=True, slots=True)
class SessionSpec:
    day: date
    opens_at: datetime
    closes_at: datetime

    def __post_init__(self) -> None:
        if type(self.day) is not date:
            raise HistoryStoreError("Session day must be a date")
        start, stop = _utc(self.opens_at).astimezone(ET), _utc(self.closes_at).astimezone(ET)
        if (start.date() != self.day or stop.date() != self.day
                or start.time() != time(9, 30) or not start < stop
                or stop.time() > time(16) or stop.second or stop.microsecond
                or stop.minute % 5):
            raise HistoryStoreError("Sessions require a 09:30 ET open and an aligned close no later than 16:00 ET")
        object.__setattr__(self, "opens_at", start)
        object.__setattr__(self, "closes_at", stop)

    def to_dict(self) -> dict[str, str]:
        return {"day": str(self.day), "opens_at": _stamp(self.opens_at),
                "closes_at": _stamp(self.closes_at)}


def _session(value: Mapping[str, Any]) -> SessionSpec:
    return SessionSpec(date.fromisoformat(value["day"]),
                       datetime.fromisoformat(value["opens_at"]),
                       datetime.fromisoformat(value["closes_at"]))


@dataclass(frozen=True, slots=True)
class HistoryRequest:
    symbol: str
    target: SessionSpec
    prior_sessions: tuple[SessionSpec, ...]
    calendar_version: str = "supplied-session-schedule"
    lookback_sessions: int = 30
    provider: str = PROVIDER
    volume_basis: str = VOLUME_BASIS
    definition_version: int = DEFINITION_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        object.__setattr__(self, "provider", _text(self.provider, "Provider"))
        object.__setattr__(self, "volume_basis", _text(self.volume_basis, "Volume basis"))
        object.__setattr__(self, "calendar_version", _text(self.calendar_version, "Calendar version"))
        sessions = tuple(self.prior_sessions)
        if (isinstance(self.lookback_sessions, bool) or not isinstance(self.lookback_sessions, int)
                or not 1 <= self.lookback_sessions <= 252
                or len(sessions) != self.lookback_sessions):
            raise HistoryStoreError("Supply exactly the configured number of prior sessions (1–252)")
        if not isinstance(self.target, SessionSpec) or any(not isinstance(s, SessionSpec) for s in sessions):
            raise HistoryStoreError("History requests require explicit session schedules")
        days = tuple(s.day for s in sessions)
        if days != tuple(sorted(set(days))) or any(day >= self.target.day for day in days):
            raise HistoryStoreError("Prior sessions must be unique, ordered, and strictly before the target session")
        object.__setattr__(self, "prior_sessions", sessions)
        if type(self.definition_version) is not int or self.definition_version not in (STRICT_DEFINITION_VERSION, DEFINITION_VERSION):
            raise HistoryStoreError("Unsupported historical definition version")

    def to_dict(self) -> dict[str, Any]:
        result = {
            "symbol": self.symbol, "target": self.target.to_dict(),
            "prior_sessions": [session.to_dict() for session in self.prior_sessions],
            "calendar_version": self.calendar_version, "lookback_sessions": self.lookback_sessions,
            "provider": self.provider, "volume_basis": self.volume_basis,
            "definition_version": self.definition_version, "frequency_minutes": 5,
            "short_session_policy": "cumulative_through_min_time_or_actual_close_v1",
        }
        if self.definition_version == DEFINITION_VERSION:
            result["missing_interval_policy"] = "schwab_nonempty_session_sum_reported_volume_v2"
        return result

    @property
    def request_key(self) -> str:
        return _hash(_json(self.to_dict()))


def _request(value: Mapping[str, Any]) -> HistoryRequest:
    if value.get("definition_version") not in (STRICT_DEFINITION_VERSION, DEFINITION_VERSION) or value.get("frequency_minutes") != 5:
        raise HistoryStoreError("Unsupported history definition or frequency")
    result = HistoryRequest(
        value["symbol"], _session(value["target"]),
        tuple(_session(item) for item in value["prior_sessions"]),
        value["calendar_version"], value["lookback_sessions"],
        value["provider"], value["volume_basis"], value["definition_version"],
    )
    if result.to_dict() != value:
        raise HistoryStoreError("Unknown or inconsistent historical calculation policy")
    return result


@dataclass(frozen=True, slots=True)
class BaselinePoint:
    through_minute: int
    median_volume: float | None
    contributing_sessions: int
    expected_sessions: int
    missing_sessions: tuple[date, ...]
    short_sessions: tuple[date, ...]
    reported_intervals: int | None = None
    omitted_intervals: int | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "through_minute": self.through_minute, "median_volume": self.median_volume,
            "contributing_sessions": self.contributing_sessions,
            "expected_sessions": self.expected_sessions,
            "missing_sessions": [str(day) for day in self.missing_sessions],
            "short_sessions": [str(day) for day in self.short_sessions],
        }
        if self.reported_intervals is not None or self.omitted_intervals is not None:
            result.update(reported_intervals=self.reported_intervals, omitted_intervals=self.omitted_intervals)
        return result


@dataclass(frozen=True, slots=True)
class PreparedBaseline:
    symbol: str
    target_session: date
    lookback_sessions: int
    provider: str
    volume_basis: str
    target_open_utc: datetime
    target_close_utc: datetime
    calendar_version: str
    definition_version: int
    prepared_at_utc: datetime
    source_fingerprint: str
    source_ids: tuple[str, ...]
    request_key: str
    status: str
    reason: str
    points: tuple[BaselinePoint, ...]

    def point_at(self, through: datetime) -> BaselinePoint | None:
        local = _utc(through).astimezone(ET)
        if (local.date() != self.target_session or local.second or local.microsecond
                or not self.target_open_utc < local <= self.target_close_utc):
            return None
        minute = local.hour * 60 + local.minute
        return next((point for point in self.points if point.through_minute == minute), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "target_session": str(self.target_session),
            "lookback_sessions": self.lookback_sessions, "provider": self.provider,
            "volume_basis": self.volume_basis, "target_open_utc": _stamp(self.target_open_utc),
            "target_close_utc": _stamp(self.target_close_utc), "calendar_version": self.calendar_version,
            "definition_version": self.definition_version, "prepared_at_utc": _stamp(self.prepared_at_utc),
            "source_fingerprint": self.source_fingerprint, "source_ids": list(self.source_ids),
            "request_key": self.request_key, "status": self.status, "reason": self.reason,
            "points": [point.to_dict() for point in self.points],
        }


def _baseline(value: Mapping[str, Any]) -> PreparedBaseline:
    points = tuple(BaselinePoint(
        item["through_minute"], item["median_volume"], item["contributing_sessions"],
        item["expected_sessions"], tuple(date.fromisoformat(d) for d in item["missing_sessions"]),
        tuple(date.fromisoformat(d) for d in item["short_sessions"]),
        item.get("reported_intervals"), item.get("omitted_intervals"),
    ) for item in value["points"])
    return PreparedBaseline(
        value["symbol"], date.fromisoformat(value["target_session"]),
        value["lookback_sessions"], value["provider"], value["volume_basis"],
        datetime.fromisoformat(value["target_open_utc"]), datetime.fromisoformat(value["target_close_utc"]),
        value["calendar_version"], value["definition_version"], datetime.fromisoformat(value["prepared_at_utc"]),
        value["source_fingerprint"], tuple(value["source_ids"]), value["request_key"],
        value["status"], value["reason"], points,
    )


def _bar_dict(bar: OverlayCandle) -> dict[str, Any]:
    return {"symbol": bar.symbol, "start_et": bar.start_et.isoformat(),
            "open": bar.open, "high": bar.high, "low": bar.low,
            "close": bar.close, "volume": bar.volume}


def _bar(value: Mapping[str, Any]) -> OverlayCandle:
    return OverlayCandle(value["symbol"], datetime.fromisoformat(value["start_et"]),
                         value["open"], value["high"], value["low"], value["close"], value["volume"])


def _selected_raw_bars(raw: bytes, symbol: str, sessions: tuple[SessionSpec, ...]) -> tuple[OverlayCandle, ...]:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or _symbol(payload.get("symbol")) != symbol:
            raise HistoryStoreError("Raw history response symbol does not match the request")
        if not isinstance(payload.get("candles"), list):
            raise HistoryStoreError("Raw history response must contain a candle list")
        by_day = {s.day: s for s in sessions}
        result = []
        seen = set()
        previous = None
        for item in payload["candles"]:
            if not isinstance(item, dict):
                raise HistoryStoreError("Raw candle must be a JSON object")
            start = _epoch_ms_to_et(item.get("datetime"))
            if previous is not None and start <= previous:
                raise HistoryStoreError("Raw history contains duplicate or out-of-order interval timestamps")
            previous = start
            session = by_day.get(start.date())
            if session is None or start < session.opens_at or start + OHLCV_INTERVAL > session.closes_at:
                continue
            bar = OverlayCandle(symbol, start, _number(item, "open"), _number(item, "high"),
                                _number(item, "low"), _number(item, "close"), _volume(item))
            if bar.start_et in seen:
                raise HistoryStoreError("Raw history contains duplicate interval timestamps")
            seen.add(bar.start_et)
            result.append(bar)
        return tuple(sorted(result, key=lambda b: b.start_et))
    except (KeyError, TypeError, ValueError, OverflowError, OSError, ObservationOverlayDataError) as error:
        if isinstance(error, HistoryStoreError):
            raise
        raise HistoryStoreError(f"Invalid raw history response: {error}") from error


class HistoryStore:
    """One local catalog with immutable history generations.

    Construction and lookup do not create files. Only ingest/prepare create the
    store. Writes use short transactions and SQLite's ordinary rollback journal;
    this is not a shared network database or an automatic fetching service.
    """

    def __init__(self, data_root: str | Path):
        self.root = Path(data_root).expanduser().resolve() / "history"
        self.database_path = self.root / "reference_stats.sqlite3"
        self.provider_data_root = self.root / "provider_data"
        # Bound batch-preparation memory instead of retaining all of Uni's
        # decoded bar histories. Thirty one-day generations still fit together.
        self._source_cache: OrderedDict[str, tuple[tuple[Any, ...], dict[str, Any]]] = OrderedDict()

    @contextmanager
    def _connect(self, *, write: bool = False):
        if write:
            self.root.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.database_path, timeout=2)
        else:
            connection = sqlite3.connect(self.database_path.as_uri() + "?mode=ro", uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION and not (write and version == 0):
            connection.close()
            raise HistoryStoreError(f"Unsupported history catalog schema {version}")
        if write and version == 0:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    source_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
                    provider TEXT NOT NULL, volume_basis TEXT NOT NULL,
                    acquired_at_utc TEXT NOT NULL, raw_sha256 TEXT NOT NULL,
                    normalized_sha256 TEXT NOT NULL, relative_directory TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history_sessions (
                    symbol TEXT NOT NULL, provider TEXT NOT NULL, volume_basis TEXT NOT NULL,
                    session_date TEXT NOT NULL, source_id TEXT NOT NULL,
                    acquired_at_utc TEXT NOT NULL,
                    PRIMARY KEY(symbol, provider, volume_basis, session_date, source_id),
                    UNIQUE(symbol,provider,volume_basis,session_date,acquired_at_utc)
                );
                CREATE INDEX IF NOT EXISTS history_latest ON history_sessions
                    (symbol,provider,volume_basis,session_date,acquired_at_utc DESC);
                CREATE TABLE IF NOT EXISTS baselines (
                    id INTEGER PRIMARY KEY, request_key TEXT NOT NULL,
                    symbol TEXT NOT NULL, target_session TEXT NOT NULL,
                    lookback_sessions INTEGER NOT NULL, provider TEXT NOT NULL,
                    volume_basis TEXT NOT NULL, definition_version INTEGER NOT NULL,
                    source_fingerprint TEXT NOT NULL, prepared_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
                    UNIQUE(request_key,source_fingerprint)
                );
                CREATE INDEX IF NOT EXISTS baseline_lookup ON baselines
                    (symbol,target_session,lookback_sessions,provider,volume_basis,definition_version);
                PRAGMA user_version=1;
            """)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _write_immutable(path: Path, content: bytes) -> None:
        if path.exists():
            if path.read_bytes() != content:
                raise HistoryStoreError(f"Immutable historical evidence differs: {path.name}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".history-", delete=False) as temporary:
            temporary.write(content)
            temporary.flush()
            temporary_path = Path(temporary.name)
        try:
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)

    def ingest(
        self, *, symbol: str, bars: tuple[OverlayCandle, ...],
        sessions: tuple[SessionSpec, ...], raw_payload: bytes,
        acquired_at_utc: datetime, request_metadata: Mapping[str, Any],
        provider: str = PROVIDER, volume_basis: str = VOLUME_BASIS,
    ) -> str:
        symbol, provider, volume_basis = _symbol(symbol), _text(provider, "Provider"), _text(volume_basis, "Volume basis")
        received = _utc(acquired_at_utc)
        sessions = tuple(sessions)
        if (not sessions or any(not isinstance(s, SessionSpec) for s in sessions)
                or len({s.day for s in sessions}) != len(sessions)):
            raise HistoryStoreError("Source history requires unique explicit session schedules")
        sessions = tuple(sorted(sessions, key=lambda s: s.day))
        if any(s.closes_at > received for s in sessions):
            raise HistoryStoreError("Historical source sessions must have closed before acquisition")
        if not isinstance(raw_payload, bytes) or not raw_payload:
            raise HistoryStoreError("Exact nonempty response bytes are required")
        if not isinstance(request_metadata, Mapping):
            raise HistoryStoreError("Request metadata must be a JSON mapping")
        bars = tuple(sorted(bars, key=lambda b: b.start_et))
        if bars != _selected_raw_bars(raw_payload, symbol, sessions):
            raise HistoryStoreError("Normalized history does not match the retained provider response")
        normalized = _json({"version": 1, "symbol": symbol,
                            "sessions": [s.to_dict() for s in sessions],
                            "bars": [_bar_dict(bar) for bar in bars]})
        manifest = _json({"version": 1, "symbol": symbol, "provider": provider,
                          "volume_basis": volume_basis, "acquired_at_utc": _stamp(received),
                          "raw_sha256": _hash(raw_payload), "normalized_sha256": _hash(normalized),
                          "request": dict(request_metadata)})
        source_id = _hash(manifest)
        relative = Path("provider_data") / source_id[:2] / source_id
        directory = self.root / relative
        self._write_immutable(directory / "response.json", raw_payload)
        self._write_immutable(directory / "normalized.json", normalized)
        self._write_immutable(directory / "manifest.json", manifest)
        try:
            with self._connect(write=True) as connection:
                for session in sessions:
                    conflict = connection.execute(
                        "SELECT source_id FROM history_sessions WHERE symbol=? AND provider=? AND volume_basis=? "
                        "AND session_date=? AND acquired_at_utc=? AND source_id<>? LIMIT 1",
                        (symbol, provider, volume_basis, str(session.day), _stamp(received), source_id),
                    ).fetchone()
                    if conflict is not None:
                        raise HistoryStoreError("Conflicting source generations have the same acquisition timestamp")
                connection.execute("INSERT OR IGNORE INTO sources VALUES (?,?,?,?,?,?,?,?)",
                                   (source_id, symbol, provider, volume_basis, _stamp(received),
                                    _hash(raw_payload), _hash(normalized), relative.as_posix()))
                connection.executemany("INSERT OR IGNORE INTO history_sessions VALUES (?,?,?,?,?,?)", [
                    (symbol, provider, volume_basis, str(s.day), source_id, _stamp(received)) for s in sessions
                ])
        except sqlite3.Error as error:
            raise HistoryStoreError(f"Cannot write historical source catalog: {error}") from error
        return source_id

    @staticmethod
    def _latest(connection: sqlite3.Connection, request: HistoryRequest, session: SessionSpec) -> str | None:
        row = connection.execute(
            "SELECT source_id FROM history_sessions WHERE symbol=? AND provider=? AND volume_basis=? "
            "AND session_date=? ORDER BY acquired_at_utc DESC,source_id DESC LIMIT 1",
            (request.symbol, request.provider, request.volume_basis, str(session.day)),
        ).fetchone()
        return row[0] if row else None

    def _read_source(self, connection: sqlite3.Connection, source_id: str) -> dict[str, Any]:
        row = connection.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
        if row is None:
            raise HistoryStoreError("Historical catalog references an absent source")
        directory = (self.root / row["relative_directory"]).resolve()
        if not directory.is_relative_to(self.provider_data_root):
            raise HistoryStoreError("Historical source path is outside provider_data")
        files = tuple(directory / name for name in ("manifest.json", "response.json", "normalized.json"))
        try:
            signature = tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns, path.stat().st_ctime_ns)
                              for path in files) + tuple(row)
            cached = self._source_cache.get(source_id)
            if cached is not None and cached[0] == signature:
                self._source_cache.move_to_end(source_id)
                return cached[1]
            manifest_raw, raw, normalized_raw = (path.read_bytes() for path in files)
            if (_hash(manifest_raw) != source_id or _hash(raw) != row["raw_sha256"]
                    or _hash(normalized_raw) != row["normalized_sha256"]):
                raise HistoryStoreError("Historical source failed its content hash check")
            manifest, normalized = json.loads(manifest_raw), json.loads(normalized_raw)
            for key in ("symbol", "provider", "volume_basis", "acquired_at_utc", "raw_sha256", "normalized_sha256"):
                if manifest.get(key) != row[key]:
                    raise HistoryStoreError("Historical source manifest and catalog disagree")
            if manifest.get("version") != 1 or normalized.get("version") != 1 or normalized.get("symbol") != row["symbol"]:
                raise HistoryStoreError("Unsupported or mismatched normalized history")
            sessions = tuple(_session(s) for s in normalized["sessions"])
            bars = tuple(_bar(b) for b in normalized["bars"])
            if bars != _selected_raw_bars(raw, row["symbol"], sessions):
                raise HistoryStoreError("Saved normalized history does not reproduce from its raw response")
            result = {"manifest": manifest, "sessions": {s.day: s for s in sessions},
                      "bars": {b.start_et: b for b in bars}}
            self._source_cache[source_id] = signature, result
            self._source_cache.move_to_end(source_id)
            while len(self._source_cache) > 32:
                self._source_cache.popitem(last=False)
            return result
        except (OSError, KeyError, ValueError, TypeError) as error:
            if isinstance(error, HistoryStoreError):
                raise
            raise HistoryStoreError(f"Cannot validate retained historical source: {error}") from error

    def _sources(self, connection: sqlite3.Connection, request: HistoryRequest):
        sources, descriptors, loaded = {}, [], {}
        for session in request.prior_sessions:
            source_id = self._latest(connection, request, session)
            descriptors.append({"day": str(session.day), "source_id": source_id})
            if source_id is None:
                sources[session.day] = None
                continue
            if source_id not in loaded:
                loaded[source_id] = self._read_source(connection, source_id)
            source = loaded[source_id]
            if (source["manifest"]["symbol"] != request.symbol
                    or source["manifest"]["provider"] != request.provider
                    or source["manifest"]["volume_basis"] != request.volume_basis
                    or source["sessions"].get(session.day) != session):
                # A changed session calendar needs acquisition/normalization
                # against that schedule; never silently reinterpret old data.
                sources[session.day] = None
            else:
                sources[session.day] = source["bars"]
        return sources, _hash(_json(descriptors)), tuple(dict.fromkeys(
            descriptor["source_id"] for descriptor in descriptors if descriptor["source_id"] is not None
        ))

    def unacquired_sessions(self, request: HistoryRequest) -> tuple[SessionSpec, ...]:
        """Return uncaptured days, not every day whose provider omitted bars.

        A valid empty/partial response remains an acquisition. This prevents a
        bounded batch from repeatedly spending its budget on the same gaps.
        Explicit refresh can request those days again when desired.
        """
        if not self.database_path.exists():
            return request.prior_sessions
        missing, loaded = [], {}
        try:
            with self._connect() as connection:
                for session in request.prior_sessions:
                    source_id = self._latest(connection, request, session)
                    try:
                        if source_id and source_id not in loaded:
                            loaded[source_id] = self._read_source(connection, source_id)
                        source = loaded.get(source_id)
                    except HistoryStoreError:
                        source = None
                    if source is None or source["sessions"].get(session.day) != session:
                        missing.append(session)
            return tuple(missing)
        except sqlite3.Error as error:
            raise HistoryStoreError(f"Cannot inspect acquired historical sessions: {error}") from error

    def missing_sessions(self, request: HistoryRequest) -> tuple[SessionSpec, ...]:
        if not self.database_path.exists():
            return request.prior_sessions
        missing, loaded = [], {}
        try:
            with self._connect() as connection:
                for session in request.prior_sessions:
                    source_id = self._latest(connection, request, session)
                    try:
                        if source_id and source_id not in loaded:
                            loaded[source_id] = self._read_source(connection, source_id)
                        source = loaded.get(source_id)
                    except HistoryStoreError:
                        source = None
                    if source is None or source["sessions"].get(session.day) != session:
                        missing.append(session)
                        continue
                    if request.definition_version == DEFINITION_VERSION:
                        if not any(session.opens_at <= t < session.closes_at for t in source["bars"]):
                            missing.append(session)
                        continue
                    start = session.opens_at
                    while start < session.closes_at:
                        if start not in source["bars"]:
                            missing.append(session)
                            break
                        start += OHLCV_INTERVAL
            return tuple(missing)
        except sqlite3.Error as error:
            raise HistoryStoreError(f"Cannot inspect historical coverage: {error}") from error

    def session_coverage(self, request: HistoryRequest) -> tuple[tuple[SessionSpec, int | None, int], ...]:
        """Return retained regular-bar counts; None means no usable source, not an empty day."""
        if not self.database_path.exists():
            sources = {}
        else:
            with self._connect() as connection:
                sources, _, _ = self._sources(connection, request)
        rows = []
        for session in request.prior_sessions:
            bars = sources.get(session.day)
            observed = (None if bars is None else
                        sum(session.opens_at <= t < session.closes_at for t in bars))
            rows.append((session, observed, (session.closes_at - session.opens_at) // OHLCV_INTERVAL))
        return tuple(rows)

    @staticmethod
    def _calculate(request: HistoryRequest, sources, fingerprint: str, source_ids: tuple[str, ...], prepared: datetime):
        sparse = request.definition_version == DEFINITION_VERSION
        if sparse and (request.provider != PROVIDER or request.volume_basis != VOLUME_BASIS):
            raise HistoryStoreError("Sparse volume policy is qualified only for the retained Schwab five-minute basis")
        curves = {}
        for session in request.prior_sessions:
            bars = sources.get(session.day)
            current, total, complete = session.opens_at, 0, bars is not None
            if sparse:
                # A whole empty day is unknown, even when its source was acquired.
                # For a nonempty completed day, zero reported volume in omitted
                # intervals is a provider-specific working assumption.
                complete = bars is not None and any(
                    session.opens_at <= t < session.closes_at for t in bars
                )
            curve = {}
            observed = expected = 0
            while current < session.closes_at:
                bar = bars.get(current) if bars is not None else None
                expected += 1
                observed += int(bar is not None)
                if not sparse:
                    complete = complete and bar is not None
                if complete and bar is not None:
                    total += bar.volume
                current += OHLCV_INTERVAL
                curve[current.hour * 60 + current.minute] = (total if complete else None, observed, expected - observed)
            curves[session.day] = curve
        points = []
        boundary = request.target.opens_at + OHLCV_INTERVAL
        while boundary <= request.target.closes_at:
            values, missing, shortened = [], [], []
            reported = omitted = 0
            for session in request.prior_sessions:
                corresponding = datetime.combine(session.day, boundary.timetz(), ET)
                stop = min(corresponding, session.closes_at)
                if session.closes_at < corresponding:
                    shortened.append(session.day)
                total, observed, absent = curves[session.day][stop.hour * 60 + stop.minute]
                if total is not None:
                    values.append(total)
                    reported += observed
                    omitted += absent
                else:
                    missing.append(session.day)
            points.append(BaselinePoint(
                boundary.hour * 60 + boundary.minute,
                float(statistics.median(values)) if not missing else None,
                len(values), request.lookback_sessions, tuple(missing), tuple(shortened),
                reported if sparse else None, omitted if sparse else None,
            ))
            boundary += OHLCV_INTERVAL
        ready = sum(point.median_volume is not None for point in points)
        status = "ready" if ready == len(points) else ("partial" if ready else "unavailable")
        reason = (f"{ready} of {len(points)} time boundaries have all {request.lookback_sessions} prior sessions. "
                  + ("Omitted intervals in nonempty sessions contribute no reported volume; entirely empty sessions remain unknown."
                     if sparse else "Missing historical intervals are not zero volume."))
        return PreparedBaseline(
            request.symbol, request.target.day, request.lookback_sessions, request.provider,
            request.volume_basis, _utc(request.target.opens_at), _utc(request.target.closes_at),
            request.calendar_version, request.definition_version, _utc(prepared), fingerprint, source_ids,
            request.request_key, status, reason, tuple(points),
        )

    def prepare(self, request: HistoryRequest, *, prepared_at_utc: datetime | None = None) -> PreparedBaseline:
        prepared = _utc(prepared_at_utc or datetime.now(UTC))
        if any(session.closes_at > prepared for session in request.prior_sessions):
            raise HistoryStoreError("A reference cannot include historical sessions that have not completed")
        try:
            with self._connect(write=True) as connection:
                sources, fingerprint, source_ids = self._sources(connection, request)
                self._validate_reference_clock(connection, source_ids, prepared)
                cached = connection.execute(
                    "SELECT payload_json,payload_sha256 FROM baselines WHERE request_key=? AND source_fingerprint=?",
                    (request.request_key, fingerprint),
                ).fetchone()
                if cached is not None:
                    result = self._decode(cached[0], request, fingerprint, cached[1])
                    if result.prepared_at_utc > prepared:
                        raise HistoryStoreError("Preparation clock precedes the saved reference generation")
                    self._validate_reference_clock(connection, result.source_ids, result.prepared_at_utc)
                    return result
                result = self._calculate(request, sources, fingerprint, source_ids, prepared)
                payload = _json({"request": request.to_dict(), "baseline": result.to_dict()}).decode("utf-8")
                connection.execute(
                    "INSERT OR IGNORE INTO baselines(request_key,symbol,target_session,lookback_sessions,provider,volume_basis,"
                    "definition_version,source_fingerprint,prepared_at_utc,payload_json,payload_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (request.request_key, request.symbol, str(request.target.day), request.lookback_sessions,
                     request.provider, request.volume_basis, request.definition_version, fingerprint, _stamp(prepared), payload,
                     _hash(payload.encode("utf-8"))),
                )
                saved = connection.execute(
                    "SELECT payload_json,payload_sha256 FROM baselines WHERE request_key=? AND source_fingerprint=?",
                    (request.request_key, fingerprint),
                ).fetchone()
                winner = self._decode(saved[0], request, fingerprint, saved[1])
                if winner.prepared_at_utc > prepared:
                    raise HistoryStoreError("Preparation clock precedes the saved reference generation")
                return winner
        except sqlite3.Error as error:
            raise HistoryStoreError(f"Cannot prepare historical reference: {error}") from error

    @staticmethod
    def _validate_reference_clock(connection, source_ids, prepared):
        prepared = _utc(prepared)
        if source_ids:
            placeholders = ",".join("?" for _ in source_ids)
            received = connection.execute(
                f"SELECT MAX(acquired_at_utc) FROM sources WHERE source_id IN ({placeholders})", source_ids,
            ).fetchone()[0]
            if received is None or datetime.fromisoformat(received) > prepared:
                raise HistoryStoreError("Historical reference preparation precedes a selected source receipt")

    @staticmethod
    def _decode(payload: str, request: HistoryRequest, fingerprint: str, checksum: str) -> PreparedBaseline:
        try:
            if _hash(payload.encode("utf-8")) != checksum:
                raise HistoryStoreError("Saved historical reference failed its checksum")
            saved = json.loads(payload)
            if _request(saved["request"]) != request:
                raise HistoryStoreError("Saved historical request identity is inconsistent")
            result = _baseline(saved["baseline"])
            if (result.request_key != request.request_key or result.source_fingerprint != fingerprint
                    or result.symbol != request.symbol or result.target_session != request.target.day
                    or result.lookback_sessions != request.lookback_sessions
                    or result.provider != request.provider or result.volume_basis != request.volume_basis
                    or result.definition_version != request.definition_version
                    or result.target_open_utc != _utc(request.target.opens_at)
                    or result.target_close_utc != _utc(request.target.closes_at)):
                raise HistoryStoreError("Saved baseline identity is inconsistent")
            expected_minutes = tuple(range(575, request.target.closes_at.hour * 60 + request.target.closes_at.minute + 1, 5))
            if tuple(point.through_minute for point in result.points) != expected_minutes:
                raise HistoryStoreError("Saved reference has inconsistent time boundaries")
            prior_days = {session.day for session in request.prior_sessions}
            for point in result.points:
                if (type(point.contributing_sessions) is not int
                        or point.expected_sessions != request.lookback_sessions
                        or not 0 <= point.contributing_sessions <= point.expected_sessions
                        or len(set(point.missing_sessions)) != len(point.missing_sessions)
                        or len(point.missing_sessions) != point.expected_sessions - point.contributing_sessions
                        or not set(point.missing_sessions).issubset(prior_days)
                        or not set(point.short_sessions).issubset(prior_days)):
                    raise HistoryStoreError("Saved reference has inconsistent session coverage")
                if request.definition_version == DEFINITION_VERSION:
                    expected_intervals = sum(
                        min(point.through_minute - 570, (s.closes_at - s.opens_at) // timedelta(minutes=1)) // 5
                        for s in request.prior_sessions if s.day not in point.missing_sessions
                    )
                    if (type(point.reported_intervals) is not int or type(point.omitted_intervals) is not int
                            or min(point.reported_intervals, point.omitted_intervals) < 0
                            or point.reported_intervals + point.omitted_intervals != expected_intervals):
                        raise HistoryStoreError("Saved reference has inconsistent sparse interval coverage")
                elif point.reported_intervals is not None or point.omitted_intervals is not None:
                    raise HistoryStoreError("Strict reference unexpectedly contains sparse interval counts")
                if point.missing_sessions:
                    valid_median = point.median_volume is None
                else:
                    valid_median = (not isinstance(point.median_volume, bool)
                                    and isinstance(point.median_volume, (float, int))
                                    and math.isfinite(point.median_volume) and point.median_volume >= 0)
                if not valid_median:
                    raise HistoryStoreError("Saved median is incompatible with its historical coverage")
            ready = sum(point.median_volume is not None for point in result.points)
            expected_status = "ready" if ready == len(result.points) else ("partial" if ready else "unavailable")
            if result.status != expected_status or result.prepared_at_utc.utcoffset() is None:
                raise HistoryStoreError("Saved baseline status or preparation time is invalid")
            return result
        except (ValueError, TypeError, KeyError) as error:
            if isinstance(error, HistoryStoreError):
                raise
            raise HistoryStoreError(f"Invalid historical baseline: {error}") from error

    def lookup(
        self, symbol: str, target_session: date, *, lookback_sessions: int = 30,
        provider: str = PROVIDER, volume_basis: str = VOLUME_BASIS,
        definition_version: int = DEFINITION_VERSION,
    ) -> PreparedBaseline | None:
        """Read exactly one dated feature; never replace it with another date.

        A newer source invalidates the materialized result until prepare runs.
        A corrupt latest source raises instead of reviving older good history.
        """
        symbol = _symbol(symbol)
        if not self.database_path.exists():
            return None
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT payload_json,payload_sha256 FROM baselines WHERE symbol=? AND target_session=? AND lookback_sessions=? "
                    "AND provider=? AND volume_basis=? AND definition_version=? ORDER BY id DESC LIMIT 1",
                    (symbol, str(target_session), lookback_sessions, provider, volume_basis, definition_version),
                ).fetchone()
                if row is None:
                    return None
                if _hash(row[0].encode("utf-8")) != row[1]:
                    raise HistoryStoreError("Saved historical reference failed its checksum")
                payload = json.loads(row[0])
                request = _request(payload["request"])
                if (request.symbol != symbol or request.target.day != target_session
                        or request.lookback_sessions != lookback_sessions or request.provider != provider
                        or request.volume_basis != volume_basis or request.definition_version != definition_version):
                    raise HistoryStoreError("Catalog lookup does not match its saved request")
                _, fingerprint, _ = self._sources(connection, request)
                if payload["baseline"]["source_fingerprint"] != fingerprint:
                    return None
                result = self._decode(row[0], request, fingerprint, row[1])
                self._validate_reference_clock(connection, result.source_ids, result.prepared_at_utc)
                return result
        except (sqlite3.Error, ValueError, KeyError, TypeError) as error:
            if isinstance(error, HistoryStoreError):
                raise
            raise HistoryStoreError(f"Cannot read historical reference: {error}") from error
