"""Exercise independent minute and selective second coverage using synthetic data."""
from contextlib import closing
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
from mb_market_data.bar_index import BarIndex, CoverageError

SHORT = date(2025, 11, 28)
SUMMER = date(2026, 7, 15)
SECOND = 10**9
OPEN = int(datetime(2025, 11, 28, 14, 30, tzinfo=UTC).timestamp()) * SECOND
CLOSE = OPEN + 210 * archive.MINUTE_NS
SUMMER_OPEN = int(datetime(2026, 7, 15, 13, 30, tzinfo=UTC).timestamp()) * SECOND
SHA = hashlib.sha256(b"synthetic seconds").hexdigest()
OTHER_SHA = hashlib.sha256(b"another response").hexdigest()


def sample(stamp):
    return access.Bar(stamp, Decimal("12.000000001"), Decimal("12.02"),
                      Decimal("11.99"), Decimal("12.01"), 1, None)


class BarReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "research #1.sqlite3"

    def minute_sources(self):
        root = self.path.parent / "originals"
        at = datetime(2026, 12, 16, 17, tzinfo=UTC)
        for day, stamp in ((SHORT, OPEN), (SUMMER, SUMMER_OPEN)):
            rows = [",".join(archive.HEADER)]
            for offset in (2, 0):
                ns = stamp + offset * archive.MINUTE_NS
                rows.append(f"X.A,3.250001,13,14,15,12,{ns},2")
            data = gzip.compress(("\n".join(rows) + "\n").encode(), mtime=0)
            archive.import_s3(root, day, io.BytesIO(data), len(data),
                              hashlib.sha256(data).hexdigest(), archive.Transfer(at, at))
        return access.sources(root, [SHORT, SUMMER])

    def test_interleaved_builds_and_lookups_survive_reopen(self):
        first, second = self.minute_sources()
        sparse = [sample(OPEN), sample(OPEN + 7 * SECOND), sample(CLOSE - SECOND)]
        with BarIndex(self.path, writable=True) as idx:
            idx.put_seconds("X.A", SHORT, sparse[::-1], source_sha256=SHA)
            with self.assertRaises(CoverageError):
                idx.get_bars("X.A", SHORT, resolution="1m")
            idx.build_day(first)
            idx.build_day(second)
            with self.assertRaises(CoverageError):
                idx.get_bars("X.A", SUMMER, resolution="1s")
            idx.put_seconds("X.A", str(SUMMER), [sample(SUMMER_OPEN)], source_sha256=OTHER_SHA)
            idx.build_day(first, rebuild=True)

        with BarIndex(self.path) as reader:
            for source in (first, second):
                symbols = ("x.a", "X.A", "MISSING")
                result = reader.get_many(symbols, str(source.day), resolution="1m")
                self.assertEqual(tuple(result), symbols)
                self.assertEqual(result, access.read_gzip(source, symbols))
                self.assertEqual(result["x.a"], [])
                self.assertEqual(result["MISSING"], [])
                self.assertEqual(len(result["X.A"]), 2)
            self.assertEqual(reader.get_bars("X.A", SHORT, resolution="1s"), sparse)
            self.assertEqual(reader.get_bars("X.A", SUMMER, resolution="1s"), [sample(SUMMER_OPEN)])
            with self.assertRaises(ValueError):
                reader.get_bars("X.A", SHORT, resolution="2s")
            with self.assertRaises(PermissionError):
                reader.put_seconds("Y", SHORT, [], source_sha256=OTHER_SHA)

    def test_preserves_large_basket_order_and_requested_empty_results(self):
        first, _ = self.minute_sources()
        symbols = tuple(f"UNSEEN{i}" for i in range(501)) + ("X.A",)
        with BarIndex(self.path, writable=True) as idx:
            idx.build_day(first)
            result = idx.get_many(symbols, SHORT, resolution="1m")
            self.assertEqual(tuple(result), symbols)
            self.assertEqual(result, access.read_gzip(first, symbols))
            for invalid in ((), ("X.A", "X.A"), "X.A"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    idx.get_many(invalid, SHORT, resolution="1m")

    def test_covered_empty_is_distinct_from_unrequested_and_later_patched(self):
        data = [sample(OPEN)]
        with BarIndex(self.path, writable=True) as writer:
            writer.put_seconds("ABC", SHORT, data, source_sha256=SHA)
            with BarIndex(self.path) as reader:
                with self.assertRaises(CoverageError):
                    reader.get_many(("ABC", "abc"), SHORT, resolution="1s")
                writer.put_seconds("abc", SHORT, [], source_sha256=OTHER_SHA)
                result = reader.get_many(("ABC", "abc"), SHORT, resolution="1s")
                self.assertEqual(result, {"ABC": data, "abc": []})
                with self.assertRaises(CoverageError):
                    reader.get_bars("ABC", SHORT, resolution="1m")

    def test_same_source_replay_allowed_conflicting_patch_preserves_original(self):
        row = sample(OPEN)._replace(volume_micros=1_123_456_789, transactions=3)
        with BarIndex(self.path, writable=True) as idx:
            idx.put_seconds("X", SHORT, [row], source_sha256=SHA)
            idx.put_seconds("X", SHORT, [row], source_sha256=SHA)
            for digest, bars in ((OTHER_SHA, [row]), (SHA, [row._replace(volume_micros=2)]),
                                 (SHA, [])):
                with self.subTest(digest=digest, bars=bars), self.assertRaises(ValueError):
                    idx.put_seconds("X", SHORT, bars, source_sha256=digest)
        with BarIndex(self.path) as reader:
            self.assertEqual(reader.get_bars("X", SHORT, resolution="1s"), [row])

    def test_corrupt_second_block_is_not_an_empty_or_unrequested_series(self):
        with BarIndex(self.path, writable=True) as idx:
            idx.put_seconds("X", SHORT, [sample(OPEN)], source_sha256=SHA)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocks SET payload=? WHERE resolution='1s'", (b"broken",))
        with BarIndex(self.path) as reader:
            with self.assertRaisesRegex(ValueError, "checksum"):
                reader.get_bars("X", SHORT, resolution="1s")

    def test_invalid_seconds_cannot_publish_partial_coverage(self):
        good = sample(OPEN)
        invalid = (good, sample(OPEN - SECOND), sample(CLOSE), sample(OPEN + 1),
                   sample(OPEN + SECOND)._replace(open=12.0),
                   sample(OPEN + SECOND)._replace(close=Decimal("NaN")),
                   sample(OPEN + SECOND)._replace(volume_micros=1.5),
                   sample(OPEN + SECOND)._replace(transactions=-1))
        with BarIndex(self.path, writable=True) as idx:
            for row in invalid:
                with self.subTest(row=row), self.assertRaises(ValueError):
                    idx.put_seconds("X", SHORT, [good, row], source_sha256=SHA)
            with self.assertRaises(ValueError):
                idx.put_seconds("X", SHORT, [good], source_sha256="z" * 64)
            with self.assertRaises(CoverageError):
                idx.get_bars("X", SHORT, resolution="1s")
