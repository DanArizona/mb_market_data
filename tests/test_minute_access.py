"""Read equivalent exact minute bars from raw and indexed synthetic files."""
from contextlib import closing
import csv
from datetime import UTC, date, datetime
from decimal import Decimal
import gzip
import hashlib
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import minute_access as access
from mb_market_data import minute_archive as archive

SHORT = date(2025, 11, 28)
SUMMER = date(2026, 7, 15)
WINTER = date(2026, 12, 15)
AT = datetime(2026, 12, 16, 17, tzinfo=UTC)


def ns(day, hour, minute=0):
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC).timestamp()) * 10**9


def row(symbol, stamp, volume="7.250001", trades="2"):
    return (symbol, volume, "9.00100", "10.0102", "11", "8.90", stamp, trades)


class MinuteAccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "source files"

    def seed(self, day, rows):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(archive.HEADER)
        writer.writerows(rows)
        raw = gzip.compress(buf.getvalue().encode("utf-8-sig"), mtime=0)
        archive.import_s3(self.root, day, io.BytesIO(raw), len(raw),
                          hashlib.sha256(raw).hexdigest(), archive.Transfer(AT, AT))

    def test_real_calendar_regular_bounds_sparse_and_exact_fields(self):
        self.seed(SHORT, [row("X", ns(SHORT, 14, 29)), row("X", ns(SHORT, 14, 30)),
                          row("X", ns(SHORT, 17, 59)), row("X", ns(SHORT, 18))])
        self.seed(SUMMER, [row("X", ns(SUMMER, 13, 29)), row("X", ns(SUMMER, 13, 30)),
                           row("X", ns(SUMMER, 20))])
        # 02:00 UTC is 21:00 ET the previous evening in this December file.
        self.seed(WINTER, [row("X", ns(WINTER, 2)), row("X", ns(WINTER, 20, 59)),
                           row("X.A", ns(WINTER, 15)), row("x", ns(WINTER, 16)),
                           row("X", ns(WINTER, 14, 30), "0.000001", ""),
                           row("X", ns(WINTER, 21))])
        sources = access.sources(self.root, [SHORT, SUMMER, WINTER])
        self.assertEqual([s.minutes for s in sources], [210, 390, 390])
        symbols = ("X", "MISSING", "X.A", "x")
        expected = [access.read_gzip(source, symbols) for source in sources]
        self.assertEqual([b.start_ns for b in expected[0]["X"]],
                         [ns(SHORT, 14, 30), ns(SHORT, 17, 59)])
        self.assertEqual([b.start_ns for b in expected[1]["X"]], [ns(SUMMER, 13, 30)])
        winter = expected[2]
        self.assertEqual(winter["MISSING"], [])
        self.assertEqual(len(winter["x"]), 1)
        self.assertEqual(len(winter["X.A"]), 1)
        self.assertEqual(len(winter["X"]), 2)
        self.assertEqual(winter["X"][0], (ns(WINTER, 14, 30), Decimal("9.001"),
                         Decimal("11"), Decimal("8.90"), Decimal("10.0102"), 1, None))
        self.assertEqual(winter["X"][1].volume_micros, 7_250_001)
        self.assertEqual(winter["X"][1].transactions, 2)
        for compressed in (False, True):
            path = self.root.parent / f"store # {compressed}.sqlite3"
            with self.subTest(compressed=compressed), closing(access.BlockStore(path, compressed)) as db:
                db.create()
                for source in sources:
                    blocks, counts = access.group_day(source)
                    self.assertEqual(counts["X"], len(access.read_gzip(source, ("X",))["X"]))
                    db.insert(source.day, blocks)
                    db.verify(source.day, blocks)
                db.reopen()
                for source, original in zip(sources, expected):
                    self.assertEqual(db.read(source, symbols), original)
                with self.assertRaises(sqlite3.OperationalError):
                    db.db.execute("DELETE FROM bars")

    def test_duplicate_symbol_minute_rejected_even_if_values_agree(self):
        first = row("X", ns(SHORT, 15))
        self.seed(SHORT, [first, row("Z", ns(SHORT, 15)), first])
        self.seed(SUMMER, [row("X", ns(SUMMER, 15))])
        with self.assertRaisesRegex(ValueError, "duplicate minute"):
            access.group_day(access.sources(self.root, [SHORT, SUMMER])[0])

    def test_no_silent_volume_rounding(self):
        for volume in ("0.0000001", "-2", "NaN"):
            with self.subTest(volume=volume), self.assertRaises(ValueError):
                access.bar(row("X", ns(SHORT, 15), volume)[1:])

    def test_detects_wrong_block_and_refuses_existing_target(self):
        path = self.root.parent / "scratch.sqlite3"
        with closing(access.BlockStore(path, False)) as db:
            db.create()
            db.insert(SHORT, {"X": b"abc"})
            with self.assertRaisesRegex(ValueError, "block mismatch"):
                db.verify(SHORT, {"X": b"abd"})
            with self.assertRaisesRegex(ValueError, "block count"):
                db.verify(SHORT, {"X": b"abc", "Y": b"def"})
        with self.assertRaises(FileExistsError):
            access.BlockStore(path, True).create()
