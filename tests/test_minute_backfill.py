"""Exercise the minute backfill CLI against disposable files and fake S3 replies."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_minute_backfill as b
from mb_market_data import minute_archive as archive

# The weekend and Christmas sit between these four sessions.
FRI, MON, TUE, THU = (date(2024, 12, d) for d in (20, 23, 24, 26))
CUTOFF = datetime(2024, 12, 27, 16, tzinfo=UTC)  # 11 ET
SECRET = "synthetic-private-value"


def payload(day):
    ts = int(datetime(day.year, day.month, day.day, 10, tzinfo=archive.ET).timestamp())
    rows = ("ticker,volume,open,close,high,low,window_start,transactions\n"
            f"TEST,7.000001,2,3,4,1,{ts * 10**9},2\n")
    return gzip.compress(rows.encode(), mtime=0)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "test archive"
        self.clock = self.enterContext(patch.object(b, "now", return_value=CUTOFF))
        self.unlock = self.enterContext(patch.object(b.s3, "unlock", return_value=("id", SECRET)))
        self.get = self.enterContext(patch.object(b.s3, "fetch_once", side_effect=self.deliver))
        self.failure = None

    def deliver(self, access, secret, *, day, sink):
        if self.failure is not None and day == MON:
            sink.write(b"partial")
            raise self.failure
        raw = payload(day)
        sink.write(raw)
        return len(raw), hashlib.sha256(raw).hexdigest()

    def command(self, *flags):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = b.main(["--archive-root", str(self.root), *flags])
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn(SECRET, out.getvalue())
        self.output = out.getvalue()
        return code

    def invoke(self, start=FRI, through=THU, limit=4, fetch=True, expected=0):
        args = ["--start", str(start), "--through", str(through), "--max-files", str(limit)]
        if fetch:
            args.extend(["--fetch", "--ecfg", "fake.ecfg"])
        code = self.command(*args)
        self.assertEqual(code, expected, self.output)

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*") if p.is_file()}

    def requested(self):
        return [call.kwargs["day"] for call in self.get.call_args_list]

    def test_offline_preview_has_no_side_effects(self):
        self.invoke(fetch=False, limit=2)
        self.assertIn("PLAN_ONLY", self.output)
        self.assertFalse(self.root.exists())
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def test_explicit_bounds_required_before_unlock(self):
        end = ["--through", str(THU)]
        for args in (["--max-files", "2"], end, [*end, "--max-files", "0"],
                     [*end, "--max-files", "-1"], [*end, "--max-files", "501"],
                     [*end, "--max-files", "1.5"], [*end, "--max-f", "2"]):
            with self.subTest(args=args):
                self.assertEqual(self.command(*args, "--fetch", "--ecfg", "fake.ecfg"), 2)
        self.assertFalse(self.root.exists())
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def test_default_start_and_upper_limit(self):
        code = self.command("--through", str(archive.START), "--max-files", "500",
                            "--fetch", "--ecfg", "fake.ecfg")
        self.assertEqual(code, 0, self.output)
        self.assertEqual(self.requested(), [archive.START])

    def test_oldest_missing_first_cap_holidays_and_repeat(self):
        self.invoke(MON, MON)
        saved = self.snapshot()
        self.get.reset_mock()
        self.unlock.reset_mock()
        self.invoke(limit=2)
        self.assertEqual(self.requested(), [FRI, TUE])
        self.unlock.assert_called_once()
        for path, state in saved.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), state)
        self.invoke(limit=2)
        self.assertEqual(self.requested(), [FRI, TUE, THU])
        self.assertEqual(archive.run(self.root, FRI, THU, CUTOFF)["verified"], 4)
        before = self.snapshot()
        self.unlock.reset_mock()
        self.get.reset_mock()
        self.invoke()
        self.assertEqual(self.snapshot(), before)
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def test_next_day_eleven_eastern_and_only_pending(self):
        self.clock.return_value = CUTOFF - timedelta(seconds=1)
        self.invoke(THU, THU)
        self.unlock.assert_not_called()
        self.get.assert_not_called()
        self.invoke(TUE, THU)
        self.assertEqual(self.requested(), [TUE])
        self.clock.return_value = CUTOFF
        self.invoke(TUE, THU)
        self.assertEqual(self.requested(), [TUE, THU])

    def test_damage_beyond_download_cap_blocks_unlock(self):
        self.invoke(THU, THU)
        self.unlock.reset_mock()
        self.get.reset_mock()
        path = next(self.root.rglob(f"{THU}.csv.gz"))
        receipt = path.with_name("receipt.json")
        raw = path.read_bytes()
        path.write_bytes(bytes(len(raw)))
        before = self.snapshot()
        self.invoke(limit=1, expected=2)
        self.assertEqual(self.snapshot(), before)
        path.write_bytes(raw)
        fields = json.loads(receipt.read_text(encoding="utf-8"))
        fields["object_key"] = archive.object_key(MON)
        receipt.write_text(json.dumps(fields), encoding="utf-8")
        before = self.snapshot()
        self.invoke(limit=1, expected=2)
        self.assertEqual(self.snapshot(), before)
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def check_resume(self, fault):
        self.failure = fault
        self.invoke(expected=2)
        self.assertEqual(self.requested(), [FRI, MON])
        self.assertEqual(archive.run(self.root, FRI, THU, CUTOFF)["verified"], 1)
        self.assertFalse(list(self.root.rglob(f"{MON}.csv.gz")))
        self.get.reset_mock()
        self.failure = None
        self.invoke()
        self.assertEqual(self.requested(), [MON, TUE, THU])
        self.assertEqual(archive.run(self.root, FRI, THU, CUTOFF)["verified"], 4)

    def test_no_automatic_retry_after_http_error(self):
        self.check_resume(b.s3.Review("HTTP 429"))

    def test_resume_after_interruption(self):
        self.check_resume(KeyboardInterrupt())

    def test_transport_exception_text_redacted(self):
        self.check_resume(TimeoutError(SECRET))

    def test_unlock_failure_redacted_before_network(self):
        self.unlock.side_effect = RuntimeError(SECRET)
        self.invoke(expected=2)
        self.get.assert_not_called()
        self.assertEqual(self.snapshot(), {})

    def timed(self, stop):
        return self.command("--start", str(FRI), "--through", str(THU),
                            "--max-files", "4", "--stop-at-et", stop,
                            "--fetch", "--ecfg", "fake.ecfg")

    def test_expired_cutoff_no_unlock_and_no_implicit_roll_to_tomorrow(self):
        for stop in ("10:59", "11:00"):
            with self.subTest(cutoff=stop):
                self.assertEqual(self.timed(stop), 3)
                self.assertIn("PAUSED", self.output)
        for stop in ("24:00", "11:60", "11:00:00", "9:00", "11:00Z"):
            with self.subTest(cutoff=stop):
                self.assertEqual(self.timed(stop), 2)
        self.unlock.assert_not_called()
        self.get.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_cutoff_while_unlocking(self):
        def delayed_unlock(path):
            self.clock.return_value = CUTOFF + timedelta(minutes=1)
            return "id", SECRET
        self.unlock.side_effect = delayed_unlock
        self.assertEqual(self.timed("11:01"), 3)
        self.unlock.assert_called_once()
        self.get.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_in_flight_file_commits_before_cutoff_pause_then_resumes(self):
        def delayed(*args, **kwargs):
            self.clock.return_value = CUTOFF + timedelta(minutes=1)
            return self.deliver(*args, **kwargs)
        self.get.side_effect = delayed
        self.assertEqual(self.timed("11:01"), 3)
        self.assertEqual(self.requested(), [FRI])
        self.assertIn("PAUSED", self.output)
        self.assertEqual(archive.run(self.root, FRI, THU, CUTOFF)["verified"], 1)
        self.assertEqual(self.timed("11:02"), 0)
        self.assertEqual(self.requested(), [FRI, MON, TUE, THU])

    def test_preflight_and_between_file_disk_checks(self):
        from types import SimpleNamespace
        low = SimpleNamespace(free=64 * 1024**2)
        good = SimpleNamespace(free=4 * 1024**3)
        with patch.object(b.shutil, "disk_usage", return_value=low):
            self.invoke(expected=2)
            self.unlock.assert_not_called()
            self.get.assert_not_called()
        with patch.object(b.shutil, "disk_usage", side_effect=[good, good, low]):
            self.invoke(expected=2)
        self.assertIn("free", self.output)
        self.assertEqual(self.requested(), [FRI])
        self.assertEqual(archive.run(self.root, FRI, THU, CUTOFF)["verified"], 1)

    def test_missing_retained_pilot_blocks_even_outside_cap(self):
        self.clock.return_value = datetime(2026, 12, 16, 9, 33, tzinfo=UTC)
        self.invoke(date(2026, 12, 1), date(2026, 12, 4), limit=1, expected=2)
        self.assertIn("2026-12-04", self.output)
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def test_new_file_requires_full_structural_validation(self):
        def malformed(*args, **kwargs):
            data = payload(MON)  # valid gzip, wrong day
            kwargs["sink"].write(data)
            return len(data), hashlib.sha256(data).hexdigest()
        self.get.side_effect = malformed
        self.invoke(expected=2)
        self.assertEqual(self.requested(), [FRI])
        self.assertFalse(self.snapshot())

    def test_stop_if_published_receipt_does_not_match_staging(self):
        publish = archive.import_s3

        def changed(*args, **kwargs):
            stats = publish(*args, **kwargs)
            receipt = next(self.root.rglob("receipt.json"))
            saved = json.loads(receipt.read_text(encoding="utf-8"))
            receipt.write_text(json.dumps({**saved, "rows": 2}), encoding="utf-8")
            return stats

        with patch.object(archive, "import_s3", side_effect=changed):
            self.invoke(expected=2)
        self.assertIn("read-back", self.output)
        self.assertEqual(self.requested(), [FRI])
        self.assertEqual(len(self.snapshot()), 2)
