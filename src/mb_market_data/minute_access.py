"""Offline minute read experiment. All index files are disposable research copies."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
import gzip
import io
from pathlib import Path
import sqlite3
from typing import NamedTuple
import zlib

from . import minute_archive as archive


@dataclass(frozen=True)
class Source:
    day: date
    path: Path
    start_ns: int
    end_ns: int
    size: int
    digest: str
    rows: int

    @property
    def minutes(self):
        return (self.end_ns - self.start_ns) // archive.MINUTE_NS


def sources(root: Path, days: list[date]) -> list[Source]:
    """Bound the disposable benchmark separately from incremental index builds."""
    if not 2 <= len(days) <= 10 or days != sorted(set(days)):
        raise ValueError("Choose 2 to 10 different dates in ascending order")
    return [verified_source(root, day) for day in days]


@lru_cache(maxsize=16)
def _calendar(year: int):
    import exchange_calendars as xcals

    return xcals.get_calendar("XNYS", start=f"{year-1}-12-15", end=f"{year+1}-01-15")


def session_bounds(day: date) -> tuple[int, int]:
    """XNYS regular session, UTC nanoseconds, exclusive close."""
    cal = _calendar(day.year)
    if not cal.is_session(str(day)):
        raise ValueError(f"{day} is not an XNYS session")
    return (int(cal.session_open(str(day)).timestamp()) * 10**9,
            int(cal.session_close(str(day)).timestamp()) * 10**9)


def verified_source(root: Path, day: date) -> Source:
    """Authenticate receipt identity and check compressed SHA-256 for one date."""
    if day >= datetime.now(archive.ET).date():
        raise ValueError("Use completed dates before today ET")
    start, end = session_bounds(day)
    stats = archive.verified_dates(root, [day], full=False).get(day)
    if stats is None:
        raise ValueError(f"{day} is missing from the archive")
    path = archive._bundle(root, day) / f"{day}.csv.gz"
    return Source(day, path, start, end, stats["bytes"], stats["sha256"], stats["rows"])


class Bar(NamedTuple):
    start_ns: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_micros: int
    transactions: int | None


def bar(fields) -> Bar:
    volume, op, close, high, low, stamp, trades = fields
    prices = tuple(map(Decimal, (op, high, low, close)))
    if not all(v.is_finite() for v in prices):
        raise ValueError("Nonfinite price")
    num, den = Decimal(volume).as_integer_ratio()
    micros, remainder = divmod(num * 1_000_000, den)
    count = int(trades) if trades else None
    if micros < 0 or remainder or (count is not None and count < 0):
        raise ValueError("Invalid volume or transaction count")
    return Bar(int(stamp), *prices, micros, count)


def scan(source: Source, symbols=None):
    """One streaming CSV read, regardless of the number of requested symbols."""
    with gzip.open(source.path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if tuple(next(reader, ())) != archive.HEADER:
            raise ValueError(f"{source.day} unexpected header")
        count = 0
        for count, row in enumerate(reader, 1):
            if len(row) != len(archive.HEADER) or not row[0]:
                raise ValueError(f"{source.day} malformed row {count}")
            ticker = row[0]
            if symbols is not None and ticker not in symbols:
                continue
            stamp = int(row[6])
            if source.start_ns <= stamp < source.end_ns:
                if stamp % archive.MINUTE_NS:
                    raise ValueError(f"{source.day} unaligned minute for {ticker}")
                yield ticker, stamp, row[1:]
        if count != source.rows:
            raise ValueError(f"{source.day} source row count disagrees with receipt")


def group_day(source: Source) -> tuple[dict[str, bytearray], dict[str, int]]:
    """Accumulate one session only. Unsorted, interleaved tickers are supported."""
    blocks = {}
    seen = {}
    for ticker, stamp, fields in scan(source):
        bit = 1 << ((stamp - source.start_ns) // archive.MINUTE_NS)
        mask = seen.get(ticker, 0)
        if mask & bit:
            raise ValueError(f"{source.day} duplicate minute for {ticker} at {stamp}")
        seen[ticker] = mask | bit
        # Only numeric fields go in the block. Ticker is the SQL key.
        data = ",".join(fields).encode("ascii")
        if data.count(b",") != 6 or b'"' in data or b"\r" in data or b"\n" in data:
            raise ValueError(f"{source.day} invalid numeric field for {ticker}")
        if ticker not in blocks:
            blocks[ticker] = bytearray()
        blocks[ticker].extend(data)
        blocks[ticker].append(10)
    if not blocks:
        raise ValueError(f"{source.day} has no regular-session rows")
    return blocks, {ticker: mask.bit_count() for ticker, mask in seen.items()}


def read_gzip(source: Source, symbols: tuple[str, ...]) -> dict[str, list[Bar]]:
    result = {ticker: [] for ticker in symbols}
    for ticker, _, fields in scan(source, result):
        result[ticker].append(bar(fields))
    for rows in result.values():
        rows.sort(key=lambda b: b.start_ns)
    return result


class BlockStore:
    """One indexed record per date and exact ticker. All writes target a new file."""

    def __init__(self, path: Path, compressed: bool):
        self.path = path
        self.compressed = compressed
        self.db = None

    def create(self):
        self.path.touch(exist_ok=False)
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE bars (day TEXT, ticker TEXT, payload BLOB NOT NULL, "
                        "PRIMARY KEY(day,ticker)) WITHOUT ROWID")

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def reopen(self):
        self.close()
        self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)

    def insert(self, day: date, blocks: dict[str, bytearray]):
        label = str(day)
        def records():
            for ticker in sorted(blocks):
                data = blocks[ticker]
                yield label, ticker, zlib.compress(data, 3) if self.compressed else data

        with self.db:
            self.db.executemany("INSERT INTO bars VALUES (?,?,?)", records())

    def decode(self, data: bytes) -> bytes:
        return zlib.decompress(data) if self.compressed else data

    def verify(self, day: date, blocks: dict[str, bytearray]):
        count = 0
        for ticker, data in self.db.execute("SELECT ticker,payload FROM bars WHERE day=?", (str(day),)):
            if self.decode(data) != blocks[ticker]:
                raise ValueError(f"{day} block mismatch for {ticker}")
            count += 1
        if count != len(blocks):
            raise ValueError(f"{day} block count mismatch")

    def read(self, source: Source, symbols: tuple[str, ...]) -> dict[str, list[Bar]]:
        result = {ticker: [] for ticker in symbols}
        slots = ",".join("?" for _ in symbols)
        sql = f"SELECT ticker,payload FROM bars WHERE day=? AND ticker IN ({slots})"
        for ticker, data in self.db.execute(sql, (str(source.day), *symbols)):
            stream = io.StringIO(self.decode(data).decode("ascii"))
            rows = [bar(row) for row in csv.reader(stream, strict=True)]
            rows.sort(key=lambda b: b.start_ns)
            result[ticker] = rows
        return result
