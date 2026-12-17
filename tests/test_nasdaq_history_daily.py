"""Exercise daily Nasdaq maintenance offline against disposable archive evidence."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_nasdaq_history_backfill as p

FRI, SAT, SUN, MON, TUE = (date(2026, 12, d) for d in range(11, 16))
FETCH = ["--fetch", "--confirm-exclusive"]


def response(day):
    item = ""
    if day == SUN:
        item = """<item><ndaq:HaltDate>12/13/2026</ndaq:HaltDate>
        <ndaq:HaltTime>21:10:00</ndaq:HaltTime><ndaq:IssueSymbol>TEST</ndaq:IssueSymbol>
        <ndaq:ReasonCode>T1</ndaq:ReasonCode><ndaq:Mkt>Q</ndaq:Mkt></item>"""
    return 200, f"<rss><channel><title>Test</title>{item}</channel></rss>".encode()


class DailyHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "original archive"
        self.enterContext(patch.object(p, "ROOT", Path(temp.name) / "new checkout"))
        self.enterContext(patch.object(p, "DAILY_START", FRI))
        self.enterContext(patch.object(p.http.client, "HTTPSConnection",
                                       side_effect=AssertionError("network forbidden")))
        at = datetime(2026, 12, 16, 5, tzinfo=timezone.utc)
        self.clock = self.enterContext(patch.object(p, "now", return_value=at))
        self.events = []
        self.enterContext(patch.object(p.time, "sleep", side_effect=self.events.append))
        self.enterContext(patch.object(p, "fetch", side_effect=self.fetch))

    def fetch(self, day):
        self.events.append(day)
        return response(day)

    def seed(self, *dates):
        with redirect_stdout(io.StringIO()):
            p.run(self.root, list(dates), len(dates), fetcher=response, pause=lambda _: None)

    def invoke(self, *args, expected=0):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = p.main(["--daily", "--archive-root", str(self.root), *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, out.getvalue())
        return out.getvalue()

    def preview(self):
        report = json.loads(self.invoke())
        self.assertEqual(report["status"], "PLAN_ONLY")
        self.assertEqual(report["network_requests"], 0)
        self.assertIs(report["completeness_verified"], False)
        return report

    def test_date_advances_at_eastern_midnight_in_winter_and_summer(self):
        for midnight in (datetime(2026, 12, 17, 5, tzinfo=timezone.utc),
                         datetime(2027, 6, 17, 4, tzinfo=timezone.utc)):
            with self.subTest(midnight=midnight):
                p.DAILY_START = midnight.date() - timedelta(days=2)
                self.seed(p.DAILY_START)
                self.clock.return_value = midnight - timedelta(microseconds=1)
                self.assertEqual(self.preview()["pending_dates"], 0)
                self.clock.return_value = midnight
                yesterday = midnight.date() - timedelta(days=1)
                self.assertEqual(self.preview()["next_dates"], [str(yesterday)])
        self.assertEqual(self.events, [])

    def test_read_only_preview_and_oldest_gap_first(self):
        self.seed(FRI, SUN)
        with patch.object(p, "archive_lock", side_effect=AssertionError("unexpected lock")):
            report = self.preview()
        self.assertEqual(report["verified_completed_queries"], 2)
        self.assertEqual(report["source_rows"], 1)
        self.assertEqual(report["pending_dates"], 3)
        self.assertEqual(report["next_dates"], [str(SAT), str(MON), str(TUE)])
        self.assertEqual(self.events, [])
        self.invoke(*FETCH)
        self.assertEqual(self.events, [61.0, SAT])
        self.invoke(*FETCH, "--max-requests", "2")
        self.assertEqual(self.events, [61.0, SAT, 61.0, MON, 61.0, TUE])
        self.assertEqual(self.preview()["pending_dates"], 0)

    def test_weekend_capture_and_no_work_repeat(self):
        self.seed(FRI)
        self.clock.return_value = datetime(2026, 12, 14, 5, tzinfo=timezone.utc)
        self.invoke(*FETCH, "--max-requests", "2")
        self.assertEqual(self.events, [61.0, SAT, 61.0, SUN])
        self.assertEqual(p.completed(self.root, SAT)["status"], "EMPTY_RESPONSE")
        self.assertEqual(p.completed(self.root, SUN)["records"], 1)
        self.events.clear()
        with (patch.object(p, "archive_lock", side_effect=AssertionError("unexpected lock")),
              patch.object(p, "write_json", side_effect=AssertionError("unexpected write"))):
            self.invoke(*FETCH)
        self.assertEqual(self.events, [])

    def test_exclusivity_bounds_and_incompatible_flags(self):
        self.seed(FRI)
        for args in (["--fetch"], [*FETCH, "--max-requests", "0"],
                     [*FETCH, "--max-requests", "368"], ["--start", str(FRI)],
                     ["--end", str(TUE)], ["--recover-attempt", "a" * 32]):
            with self.subTest(args=args):
                self.invoke(*args, expected=2)
        self.assertEqual(self.events, [])

    def test_missing_wrong_or_uninitialized_archive_never_starts_a_new_one(self):
        self.invoke(*FETCH, expected=1)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        self.invoke(*FETCH, expected=1)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.events, [])

    def test_raw_xml_reparsed_even_beyond_budget(self):
        self.seed(FRI, SUN)
        attempt = p.completed(self.root, SUN)["attempt"]
        folder = self.root / str(SUN) / attempt
        records = folder / "records.json"
        rows = p.load(records)
        rows[0]["reason_code"] = "OTHER"
        p.write_json(records, rows)
        receipt = p.load(folder / "receipt.json")
        receipt["records_sha256"] = p.digest(records.read_bytes())
        p.write_json(folder / "receipt.json", receipt)
        # Counts, episode key and both file hashes still agree with the receipt.
        self.assertEqual(p.completed(self.root, SUN)["records"], 1)
        self.assertIn("original XML", self.invoke(*FETCH, expected=1))
        self.assertEqual(self.events, [])
        self.assertIsNone(p.completed(self.root, SAT))

    def test_existing_writer_lock_is_respected(self):
        self.seed(FRI)
        lock = self.root / "backfill.lock"
        lock.write_text("another writer", encoding="utf-8")
        self.invoke(*FETCH, expected=1)
        self.assertEqual(lock.read_text(encoding="utf-8"), "another writer")
        self.assertEqual(self.events, [])

    def test_archive_longer_than_fixed_range_and_older_holes(self):
        p.DAILY_START = date(2025, 12, 12)
        self.clock.return_value = datetime(2026, 12, 17, 5, tzinfo=timezone.utc)
        self.seed(p.DAILY_START)
        report = json.loads(self.invoke(expected=1))
        self.assertEqual(report["requested_dates"], 370)
        self.assertEqual(report["verified_completed_queries"], 1)
        self.assertEqual(report["eligible_dates"], 365)
        self.assertEqual(report["older_gaps_for_review"],
                         [f"2025-12-{d}" for d in range(13, 17)])
        self.invoke(*FETCH, expected=1)
        self.assertEqual(self.events, [61.0, date(2025, 12, 17)])
        self.assertEqual(p.catchup_start(date(2028, 2, 29)), date(2027, 2, 28))

    def test_year_boundary_rechecked_after_wait(self):
        p.DAILY_START = date(2025, 12, 16)
        self.seed(p.DAILY_START)
        midnight = datetime(2026, 12, 18, 5, tzinfo=timezone.utc)
        self.clock.return_value = midnight - timedelta(seconds=30)
        def cross_midnight(seconds):
            self.clock.return_value += timedelta(seconds=seconds)
        with patch.object(p.time, "sleep", side_effect=cross_midnight):
            self.assertIn("outside current catch-up window", self.invoke(*FETCH, expected=1))
        self.assertEqual(self.events, [])
        self.assertIsNone(p.completed(self.root, date(2025, 12, 17)))
        self.assertFalse((self.root / "backfill.lock").exists())
