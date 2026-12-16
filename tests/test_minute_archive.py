"""Offline calendar, evidence and publication checks with miniature local pilots."""
from datetime import date, datetime, timedelta, UTC
import gzip
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import minute_archive as archive


FIRST, LAST = date(2026, 12, 4), date(2026, 12, 9)
NOW = datetime(2026, 12, 16, 16, tzinfo=UTC)  # 11:00 ET
HEADER = b"ticker,volume,open,close,high,low,window_start,transactions\n"
INVALID = (ValueError, OSError, EOFError)


def row(day, hour=10, *, extra_ns=0):
    seconds = int(datetime(day.year, day.month, day.day, hour, tzinfo=archive.ET).timestamp())
    return f"TEST,12.000001,3,4,5,2,{seconds * 10**9 + extra_ns},1\n".encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


class CalendarTests(unittest.TestCase):
    def test_two_years_and_et_publication(self):
        start, end = date(2024, 12, 16), date(2026, 12, 15)
        sessions = archive.schedule(start, end, NOW - timedelta(seconds=1))
        self.assertEqual((len(sessions), sessions[0].day, sessions[-1].day), (501, start, end))
        self.assertNotIn(date(2025, 1, 9), {s.day for s in sessions})
        self.assertEqual(sum(s.early_close for s in sessions), 5)
        self.assertEqual([s.day for s in sessions if not s.due], [end])
        self.assertTrue(archive.schedule(start, end, NOW)[-1].due)

    def test_summer_publication_uses_daylight_time(self):
        day = date(2026, 7, 8)
        cutoff = datetime(2026, 7, 9, 15, tzinfo=UTC)
        self.assertFalse(archive.schedule(day, day, cutoff - timedelta(seconds=1))[0].due)
        self.assertTrue(archive.schedule(day, day, cutoff)[0].due)

    def test_invalid_reversed_current_and_empty_windows(self):
        weekend = date(2026, 12, 5)
        for start, end in [(LAST, FIRST), (FIRST, NOW.date()), (weekend, weekend)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                archive.schedule(start, end, NOW)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source = root / "retained files"
        self.target = root / "research archive"
        self.paths = {}
        for day in (FIRST, LAST):
            path = self.source / "2026" / "12" / f"{day}.csv.gz"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(HEADER + row(day), mtime=0))
            self.paths[day] = path
        self.pins = {d: digest(p.read_bytes()) for d, p in self.paths.items()}
        self.enterContext(patch.dict(archive.PILOTS, self.pins, clear=True))
        self.first = self.target / "massive/us_stocks_sip/minute_aggs_v1/2026/12" / str(FIRST)

    def check(self, write=False):
        return archive.run(self.target, FIRST, LAST, NOW, pilot_root=self.source,
                           import_pilots=write)

    def test_monday_file_keeps_sunday_overnight_activity(self):
        day = date(2026, 12, 7)
        data = gzip.compress(HEADER + row(day - timedelta(days=1), 21) + row(day))
        path = self.source / f"{day}.csv.gz"
        path.write_bytes(data)
        info = archive.inspect_file(path, day, digest(data))
        self.assertEqual((info["sha256"], info["bytes"]), (digest(data), len(data)))
        self.assertEqual((info["rows"], info["tickers"], info["overnight_rows"]), (2, 1, 1))

    def test_invalid_content_even_with_matching_digest(self):
        path = self.paths[FIRST]
        malformed = [HEADER, b"unexpected\n" + row(FIRST), HEADER + row(LAST),
                     HEADER + row(FIRST, extra_ns=1),
                     HEADER + row(FIRST - timedelta(days=1), 21) + row(FIRST)]
        cases = [gzip.compress(csv) for csv in malformed] + [b"plain", path.read_bytes()[:-4]]
        for i, data in enumerate(cases):
            path.write_bytes(data)
            with self.subTest(case=i), self.assertRaises(INVALID):
                archive.inspect_file(path, FIRST, digest(data))

    def test_read_only_plan(self):
        report = self.check()
        self.assertEqual((report["sessions"], report["pending"], report["missing"]), (4, 0, 4))
        self.assertEqual((report["pilot_files"], report["verified"], report["imported"]), (2, 0, 0))
        self.assertFalse(self.target.exists())

    def test_repeat_reuses_original_bytes_and_receipts(self):
        report = self.check(write=True)
        self.assertEqual((report["imported"], report["verified"], report["missing"]), (2, 2, 2))
        saved = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in self.target.rglob("*") if p.is_file()}
        self.assertEqual(len([p for p in saved if p.name == "receipt.json"]), 2)
        for d, p in self.paths.items():
            self.assertEqual(digest(p.read_bytes()), self.pins[d])
            self.assertEqual((self.first.parent / str(d) / p.name).read_bytes(), p.read_bytes())
        repeat = self.check(write=True)
        self.assertEqual((repeat["verified"], repeat["imported"]), (2, 0))
        for path, expected in saved.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), expected)

    def test_second_bad_or_missing_input_blocks_first_publication(self):
        self.paths[LAST].write_bytes(gzip.compress(HEADER + row(LAST, 11)))
        for case in ("changed", "missing"):
            if case == "missing":
                self.paths[LAST].unlink()
            with self.subTest(case=case), self.assertRaises(INVALID):
                self.check(write=True)
            self.assertFalse(self.first.exists())

    def test_no_overwrite_of_tampered_archive(self):
        self.check(write=True)
        path = self.first / self.paths[FIRST].name
        path.write_bytes(b"damaged")
        with self.assertRaises(INVALID):
            self.check(write=True)
        self.assertEqual(path.read_bytes(), b"damaged")

    def test_bad_or_missing_receipt_blocks_reimport(self):
        self.check(write=True)
        receipt = self.first / "receipt.json"
        receipt.write_text("{}", encoding="utf-8")
        with self.assertRaises(INVALID):
            self.check()
        receipt.unlink()
        with self.assertRaises(INVALID):
            self.check(write=True)
        self.assertFalse(receipt.exists())

    def test_local_file_for_earliest_date_requires_matching_reviewed_digest(self):
        day = date(2024, 12, 16)
        path = self.source / f"{day}.csv.gz"
        data = gzip.compress(HEADER + row(day))
        path.write_bytes(data)
        report = archive.run(self.target, day, day, NOW, local_file=path)
        self.assertEqual(report["inputs"][str(day)]["sha256"], digest(data))
        self.assertFalse(self.target.exists())
        with self.assertRaises(ValueError):
            archive.run(self.target, day, day, NOW, local_file=path, import_sha256="x")
        self.assertFalse(self.target.exists())
        saved = archive.run(self.target, day, day, NOW, local_file=path,
                            import_sha256=digest(data))
        self.assertEqual((saved["imported"], saved["verified"]), (1, 1))
        changed = gzip.compress(HEADER + row(day, 11))
        path.write_bytes(changed)
        with self.assertRaises(ValueError):
            archive.run(self.target, day, day, NOW, local_file=path,
                        import_sha256=digest(changed))
        again = archive.run(self.target, day, day, NOW)
        self.assertEqual((again["verified"], again["archived_bytes"]), (1, len(data)))

    def test_wrong_session_and_attempt_to_bypass_pilot_digest(self):
        path = self.paths[LAST]
        path.write_bytes(gzip.compress(HEADER + row(LAST, 11)))
        with self.assertRaises(ValueError):
            archive.run(self.target, FIRST, LAST, NOW, local_file=path,
                        import_sha256=digest(path.read_bytes()))
        with self.assertRaises(ValueError):
            archive.run(self.target, FIRST, FIRST, NOW, local_file=path)
        self.assertFalse(self.target.exists())

    def test_retry_after_interruption_between_publications(self):
        publish = archive._publish

        def cut(source, dest, day, stats):
            if day == LAST:
                raise OSError("simulated interruption")
            publish(source, dest, day, stats)

        with patch.object(archive, "_publish", cut), self.assertRaises(OSError):
            self.check(write=True)
        self.assertEqual(self.check()["verified"], 1)
        result = self.check(write=True)
        self.assertEqual((result["imported"], result["verified"]), (1, 2))

    def test_failed_staging_does_not_publish_partial_bundle(self):
        with patch.object(archive.shutil, "copyfileobj", return_value=None):
            with self.assertRaises(ValueError):
                self.check(write=True)
        self.assertFalse(self.first.exists())
        self.assertEqual(list(self.first.parent.iterdir()), [])

    def test_plan_separates_pilots_pending_and_missing_keys(self):
        end = date(2026, 12, 15)
        before = archive.run(self.target, archive.START, end, NOW - timedelta(minutes=1),
                             pilot_root=self.source)
        self.assertEqual(len(before["needed_keys"]), 498)
        self.assertEqual(before["pending_dates"], ["2026-12-15"])
        self.assertEqual(before["needed_keys"][0],
                         "us_stocks_sip/minute_aggs_v1/2024/12/2024-12-16.csv.gz")
        self.assertNotIn(archive.object_key(FIRST), before["needed_keys"])
        after = archive.run(self.target, archive.START, end, NOW, pilot_root=self.source)
        self.assertEqual(len(after["needed_keys"]), 499)
        self.assertEqual(after["pending_dates"], [])

    def test_no_ambiguity_or_overlap_on_import(self):
        with self.assertRaises(ValueError):
            archive.run(self.target, FIRST, LAST, NOW, import_pilots=True)
        with self.assertRaises(ValueError):
            archive.run(self.target, FIRST, LAST, NOW, import_sha256=self.pins[FIRST])
        with self.assertRaises(ValueError):
            archive.run(self.source / "child", FIRST, LAST, NOW, pilot_root=self.source,
                        import_pilots=True)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.source / "child").exists())


class CommandTests(unittest.TestCase):
    def test_default_plan_and_rejection_of_abbreviated_import(self):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        import json

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
        self.addCleanup(sys.path.pop, 0)
        import probe_minute_archive as command

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fresh"
            args = ["--archive-root", str(root), "--start", "2024-12-16",
                    "--through", "2024-12-16", "--json"]
            with patch.object(command, "datetime") as clock:
                clock.now.return_value = NOW
                with redirect_stdout(StringIO()) as buf:
                    self.assertEqual(command.main(args), 0)
                self.assertEqual(json.loads(buf.getvalue())["mode"], "PLAN_ONLY")
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    command.main(args + ["--import-p"])
            self.assertFalse(root.exists())
