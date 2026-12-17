"""Persistent XNYS regular-session bars. Minute coverage is market-wide by
date. Second coverage is explicit per ticker/date and never inferred.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import io
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Iterable
import zlib

from . import minute_access as access, minute_archive as archive
from .minute_access import Bar, Source

APP_ID = 0x4D424249  # MBBI
VERSION = 1
SECOND_NS = 1_000_000_000

_SCHEMA = (
    """CREATE TABLE minute_days(
        day TEXT PRIMARY KEY, open_ns INTEGER NOT NULL, close_ns INTEGER NOT NULL,
        source_sha TEXT NOT NULL, source_bytes INTEGER NOT NULL, source_rows INTEGER NOT NULL,
        symbols INTEGER NOT NULL, bars INTEGER NOT NULL, seal BLOB NOT NULL,
        tickers BLOB NOT NULL
    ) WITHOUT ROWID""",
    """CREATE TABLE blocks(
        resolution TEXT NOT NULL CHECK(resolution IN ('1m','1s')),
        day TEXT NOT NULL, ticker TEXT NOT NULL, source_sha TEXT NOT NULL,
        n INTEGER NOT NULL CHECK(n>=0), checksum BLOB NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY(resolution,day,ticker)
    ) WITHOUT ROWID""",
)


class CoverageError(LookupError):
    """An unindexed minute day or an unacquired second symbol/date."""


@dataclass(frozen=True)
class Totals:
    symbols: int
    bars: int


def _date(day: str | date) -> date:
    if isinstance(day, str):
        return date.fromisoformat(day)
    if type(day) is not date:
        raise ValueError("Expected a session date")
    return day


def _ticker(symbol: str):
    if not isinstance(symbol, str) or not symbol.strip() or "\x00" in symbol:
        raise ValueError("Invalid ticker")


def _schema(db):
    return tuple(r[0] for r in db.execute(
        "SELECT sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name DESC"))


def _initialize(path: Path):
    """Publish only a complete, empty schema, without replacing another file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".mb-bars-") as tmp:
        fresh = Path(tmp) / "new.sqlite3"
        with closing(sqlite3.connect(fresh)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute(f"PRAGMA user_version={VERSION}")
        if os.name == "nt":
            fresh.rename(path)  # Windows rename refuses an existing destination.
        else:
            path.hardlink_to(fresh)


def _checksum(res, day, ticker, source_sha, n, payload):
    h = hashlib.sha256(f"{res}\0{day}\0{ticker}\0{source_sha}\0{n}\0".encode())
    h.update(payload)
    return h.digest()


def _record(res, day, ticker, source_sha, n, data):
    _ticker(ticker)
    payload = zlib.compress(data, 3)
    return res, day, ticker, source_sha, n, _checksum(res, day, ticker, source_sha, n, payload), payload


def _unpack(res, day, row):
    ticker, sha, n, checksum, payload = row
    if checksum != _checksum(res, day, ticker, sha, n, payload):
        raise ValueError(f"{res} {day} {ticker} checksum mismatch")
    return zlib.decompress(payload)


def _decode(raw: bytes):
    return [access.bar(fields) for fields in csv.reader(io.StringIO(raw.decode("ascii")), strict=True)]


def _seconds_data(day: date, bars: Iterable[Bar]) -> tuple[bytes, int]:
    start, end = access.session_bounds(day)
    rows = []
    seen = set()
    for b in bars:
        if (not isinstance(b, Bar) or type(b.start_ns) is not int
                or not start <= b.start_ns < end or b.start_ns % SECOND_NS
                or b.start_ns in seen):
            raise ValueError("Invalid, duplicate or out-of-session second")
        if (not all(isinstance(p, Decimal) and p.is_finite() for p in b[1:5])
                or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
                or type(b.volume_micros) is not int or b.volume_micros < 0
                or b.transactions is not None and (type(b.transactions) is not int or b.transactions < 0)):
            raise ValueError("Invalid exact second OHLCV or transaction count")
        seen.add(b.start_ns)
        whole, part = divmod(b.volume_micros, 1_000_000)
        trades = "" if b.transactions is None else str(b.transactions)
        line = (f"{whole}.{part:06d},{b.open},{b.close},{b.high},{b.low},"
                f"{b.start_ns},{trades}\n").encode("ascii")
        rows.append((b.start_ns, line))
    return b"".join(line for _, line in sorted(rows)), len(rows)


class BarIndex:
    """Open a read-only handle by default. Use one handle per thread and a
    context manager. Writes commit independently for each complete input.
    """

    def __init__(self, path: Path, *, writable=False):
        self.path = Path(path)
        self.writable = writable

    def __enter__(self):
        path = self.path
        for p in (path, *path.parents):
            archive._plain(p)
        if not path.exists():
            if not self.writable:
                raise FileNotFoundError(path)
            _initialize(path)
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"Expected a single private index file at {path}")
        # Leave file descriptor and lock management entirely to SQLite.
        # This format uses a rollback journal. Never attach to a live WAL.
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm")):
            raise ValueError("Unexpected WAL sidecars at index path")
        mode = "rw" if self.writable else "ro"
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            if (db.execute("PRAGMA application_id").fetchone()[0] != APP_ID
                    or db.execute("PRAGMA user_version").fetchone()[0] != VERSION
                    or db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                    or _schema(db) != _SCHEMA):
                raise ValueError("Unrecognized bar index schema or version")
            if self.writable:
                db.execute("PRAGMA synchronous=FULL")
            self.db = db
            return self
        except BaseException:
            db.close()
            raise

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def _transaction(self, *, write=False):
        if write and not self.writable:
            raise PermissionError("Read-only bar index")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield

    def _day(self, source: Source):
        day = str(source.day)
        row = self.db.execute("SELECT * FROM minute_days WHERE day=?", (day,)).fetchone()
        if row is None:
            if self.db.execute("SELECT 1 FROM blocks WHERE resolution='1m' AND day=? LIMIT 1",
                               (day,)).fetchone():
                raise ValueError(f"{day} orphaned minute blocks")
            return None
        if row[:6] != self._identity(source):
            raise ValueError(f"{day} source or session changed. Review before --rebuild.")
        return row

    @staticmethod
    def _identity(source: Source):
        return (str(source.day), source.start_ns, source.end_ns, source.digest,
                source.size, source.rows)

    def status(self, source: Source) -> Totals | None:
        """Cheap metadata check. Counts alone do not certify block integrity."""
        with self._transaction():
            row = self._day(source)
            return Totals(*row[6:8]) if row else None

    def _audit(self, row, blocks=None, counts=None):
        day = row[0]
        seal = hashlib.sha256()
        tickers = []
        bars = 0
        for block in self.db.execute(
                "SELECT ticker,source_sha,n,checksum,payload FROM blocks "
                "WHERE resolution='1m' AND day=? ORDER BY ticker", (day,)):
            ticker, sha, n, checksum, payload = block
            if sha != row[3] or checksum != _checksum("1m", day, ticker, sha, n, payload):
                raise ValueError(f"{day} {ticker} block checksum mismatch")
            if blocks is not None:
                if n != counts.get(ticker) or zlib.decompress(payload) != blocks[ticker]:
                    raise ValueError(f"{day} {ticker} differs from original")
            tickers.append(ticker)
            bars += n
            seal.update(checksum)
        symbols = len(tickers)
        if ((symbols, bars, seal.digest()) != row[6:9] or not symbols
                or zlib.decompress(row[9]) != "\0".join(tickers).encode()
                or blocks is not None and len(blocks) != symbols):
            raise ValueError(f"{day} minute inventory mismatch")
        return Totals(symbols, bars)

    def verify_day(self, source: Source, *, deep=True) -> Totals:
        """Check the sealed inventory and optionally compare every block to the original."""
        with self._transaction():
            row = self._day(source)
            if row is None:
                raise CoverageError(f"Missing 1m {source.day}")
            if not deep:
                return self._audit(row)
            blocks, counts = access.group_day(source)
            archive._check_digest(source.path, source.digest)
            return self._audit(row, blocks, counts)

    def build_day(self, source: Source, *, rebuild=False) -> Totals:
        """Consume a verified minute Source. A failed replacement rolls back the day."""
        if not self.writable:
            raise PermissionError("Read-only bar index")
        day = str(source.day)
        if (source.start_ns, source.end_ns) != access.session_bounds(source.day):
            raise ValueError(f"{day} wrong XNYS session bounds")
        archive._check_digest(source.path, source.digest)
        if not rebuild and self.status(source) is not None:
            return self.verify_day(source, deep=False)
        blocks, counts = access.group_day(source)
        with self._transaction(write=True):
            if rebuild:
                deleted = self.db.execute("DELETE FROM minute_days WHERE day=?", (day,))
                if deleted.rowcount != 1:
                    raise CoverageError(f"Cannot rebuild an absent day {day}")
                self.db.execute("DELETE FROM blocks WHERE resolution='1m' AND day=?", (day,))
            elif (existing := self._day(source)) is not None:
                return self._audit(existing)  # Another writer finished while grouping.

            seal = hashlib.sha256()
            tickers = sorted(blocks)
            for ticker in tickers:
                raw = blocks[ticker]
                # Validate every numeric value, including rarely requested symbols.
                if len(_decode(raw)) != counts[ticker]:
                    raise ValueError(f"{day} {ticker} invalid block length")
                record = _record("1m", day, ticker, source.digest, counts[ticker], raw)
                self.db.execute("INSERT INTO blocks VALUES(?,?,?,?,?,?,?)", record)
                seal.update(record[5])
            catalog = zlib.compress("\0".join(tickers).encode(), 3)
            row = (*self._identity(source), len(blocks), sum(counts.values()), seal.digest(), catalog)
            self.db.execute("INSERT INTO minute_days VALUES(?,?,?,?,?,?,?,?,?,?)", row)
            totals = self._audit(self._day(source), blocks, counts)
            archive._check_digest(source.path, source.digest)
            return totals

    def counts(self, day: date | str) -> dict[str, int]:
        """Regular bar counts for reproducible minute benchmark selection."""
        return dict(self.db.execute("SELECT ticker,n FROM blocks WHERE resolution='1m' AND day=?",
                                    (str(_date(day)),)))

    def put_seconds(self, symbol: str, day: date | str, bars: Iterable[Bar], *, source_sha256: str):
        """Store one externally verified, complete regular-session series.

        Caller supplies the retained original's digest. [] explicitly attests
        to a verified empty series. Never use partial or failed requests.
        """
        _ticker(symbol)
        d = _date(day)
        if (d >= datetime.now(archive.ET).date() or not isinstance(source_sha256, str)
                or not re.fullmatch("[0-9a-f]{64}", source_sha256)):
            raise ValueError("Expected a completed date and source SHA-256")
        raw, n = _seconds_data(d, bars)
        record = _record("1s", str(d), symbol, source_sha256, n, raw)
        with self._transaction(write=True):
            existing = self.db.execute(
                "SELECT ticker,source_sha,n,checksum,payload FROM blocks "
                "WHERE resolution=? AND day=? AND ticker=?", record[:3]).fetchone()
            if existing is not None:
                if existing[1:3] != record[3:5] or _unpack("1s", str(d), existing) != raw:
                    raise ValueError(f"Conflicting 1s input for {symbol} on {d}")
                return
            self.db.execute("INSERT INTO blocks VALUES(?,?,?,?,?,?,?)", record)

    def get_bars(self, symbol: str, day: date | str, resolution="1m") -> list[Bar]:
        return self.get_many((symbol,), day, resolution)[symbol]

    def get_many(self, symbols: Iterable[str], day: date | str, resolution="1m") -> dict[str, list[Bar]]:
        """Return sparse bars in UTC start-time order for an exact resolution."""
        if resolution not in ("1m", "1s") or isinstance(symbols, str):
            raise ValueError("Expected a collection of symbols and resolution 1m or 1s")
        day = str(_date(day))
        keys = tuple(symbols)
        for symbol in keys:
            _ticker(symbol)
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("Specify at least one ticker and no duplicates")
        result = {s: [] for s in keys}
        found = set()
        with self._transaction():
            if resolution == "1m":
                minute = self.db.execute("SELECT source_sha,symbols FROM minute_days WHERE day=?",
                                         (day,)).fetchone()
                if minute is None:
                    raise CoverageError(f"Missing 1m {day}")
            for i in range(0, len(keys), 500):
                chunk = keys[i:i+500]
                slots = ",".join("?" for _ in chunk)
                sql = ("SELECT ticker,source_sha,n,checksum,payload FROM blocks "
                       f"WHERE resolution=? AND day=? AND ticker IN ({slots})")
                for row in self.db.execute(sql, (resolution, day, *chunk)):
                    raw = _unpack(resolution, day, row)
                    values = _decode(raw)
                    if len(values) != row[2] or resolution == "1m" and row[1] != minute[0]:
                        raise ValueError(f"Inconsistent block for {day} {row[0]}")
                    values.sort(key=lambda b: b.start_ns)
                    result[row[0]] = values
                    found.add(row[0])
            absent = [s for s in keys if s not in found]
            if absent:
                if resolution == "1s":
                    raise CoverageError(f"Missing 1s {day} for {', '.join(absent)}")
                # Confirm a genuine absence without reading the entire day's blocks.
                catalog = self.db.execute(
                    "SELECT tickers FROM minute_days WHERE day=?", (day,)).fetchone()[0]
                expected = set(zlib.decompress(catalog).decode().split("\0"))
                if len(expected) != minute[1] or expected.intersection(absent):
                    raise ValueError(f"Incomplete minute index for {day}")
        return result
