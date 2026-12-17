"""Rollback, repair, stale provenance and missing coverage in local SQLite."""
from contextlib import closing
from dataclasses import replace
from datetime import date
import gzip
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import bar_index as store, minute_access as access, minute_archive as archive

DAY = date(2026, 12, 15)


class BarIntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "bars.sqlite3"
        self.source = self.original("first", "3.000001")
        with store.BarIndex(self.path, writable=True) as idx:
            idx.build_day(self.source)

    def original(self, name, volume):
        start, end = access.session_bounds(DAY)
        lines = [",".join(archive.HEADER), f"A,1,2,3,4,1,{start},1",
                 f"RARE,{volume},5,6,7,4,{end - archive.MINUTE_NS},"]
        path = self.root / f"{name}.csv.gz"
        data = gzip.compress(("\n".join(lines) + "\n").encode(), mtime=0)
        path.write_bytes(data)
        return access.Source(DAY, path, start, end, len(data), hashlib.sha256(data).hexdigest(), 2)

    def test_change_requires_explicit_rebuild_and_interrupt_preserves_old_data(self):
        changed = self.original("changed", "42")
        with store.BarIndex(self.path, writable=True) as idx:
            with self.assertRaisesRegex(ValueError, "source or session changed"):
                idx.build_day(changed)
            # The old rows have been deleted and all new rows inserted at this point.
            with patch.object(idx, "_audit", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    idx.build_day(changed, rebuild=True)
        with store.BarIndex(self.path, writable=True) as idx:
            self.assertEqual(idx.verify_day(self.source), store.Totals(2, 2))
            self.assertEqual(idx.get_bars("RARE", DAY)[0].volume_micros, 3_000_001)
            idx.build_day(changed, rebuild=True)
            self.assertEqual(idx.get_bars("RARE", DAY)[0].volume_micros, 42_000_000)
            with self.assertRaises(ValueError):
                idx.verify_day(self.source)

    def test_inexact_volume_on_rare_ticker_rolls_back_all_tickers(self):
        invalid = self.original("invalid", "3.0000001")
        with store.BarIndex(self.path, writable=True) as idx:
            with self.assertRaisesRegex(ValueError, "volume"):
                idx.build_day(invalid, rebuild=True)
            idx.verify_day(self.source)

    def test_detects_stale_file_and_incorrect_session_bounds(self):
        with store.BarIndex(self.path, writable=True) as idx:
            with self.assertRaisesRegex(ValueError, "bounds"):
                idx.build_day(replace(self.source, end_ns=self.source.end_ns + archive.MINUTE_NS),
                              rebuild=True)
            self.source.path.write_bytes(self.original("replaced", "9").path.read_bytes())
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                idx.build_day(self.source)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                idx.verify_day(self.source)
            self.assertEqual(idx.get_bars("RARE", DAY)[0].volume_micros, 3_000_001)

    def test_damaged_payload_refused_on_read_reuse_and_deep_check_then_repaired(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocks SET payload=? WHERE ticker='A'", (b"corrupt",))
        with store.BarIndex(self.path, writable=True) as idx:
            for action in (lambda: idx.get_bars("A", DAY), lambda: idx.build_day(self.source),
                           lambda: idx.verify_day(self.source)):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    action()
            idx.build_day(self.source, rebuild=True)
            self.assertEqual(idx.get_bars("A", DAY), access.read_gzip(self.source, ("A",))["A"])

    def test_renamed_ticker_cannot_appear_to_be_a_verified_empty_series(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocks SET ticker='NEW' WHERE ticker='RARE'")
        with store.BarIndex(self.path) as idx:
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                idx.get_bars("RARE", DAY)
            with self.assertRaisesRegex(ValueError, "checksum"):
                idx.get_bars("NEW", DAY)
            with self.assertRaises(ValueError):
                idx.verify_day(self.source)

    def test_wrong_version_and_unrelated_database_remain_untouched(self):
        other = self.root / "other.sqlite3"
        with closing(sqlite3.connect(other)) as db, db:
            db.execute("CREATE TABLE user_data(value TEXT)")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=999")
        for target in (self.path, other):
            saved = target.read_bytes()
            with self.assertRaises(ValueError), store.BarIndex(target, writable=True):
                self.fail("unexpected schema accepted")
            self.assertEqual(target.read_bytes(), saved)

    def test_hard_link_alias_refused(self):
        other = self.root / "alias.sqlite3"
        other.hardlink_to(self.path)
        with self.assertRaises(ValueError), store.BarIndex(other, writable=True):
            self.fail("hard link accepted")
