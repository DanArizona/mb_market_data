"""Daily minute maintenance on the real XNYS calendar with synthetic S3 replies."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_minute_backfill as b
from mb_market_data import minute_archive as archive


def payload(day):
    stamp = int(datetime.combine(day, datetime.min.time(), archive.ET).timestamp())
    raw = gzip.compress((",".join(archive.HEADER) +
                         f"\nSAMPLE,10,1,1,1,1,{stamp * 10**9},1\n").encode(), mtime=0)
    return raw, hashlib.sha256(raw).hexdigest()


class DailyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "local archive"
        self.clock = self.enterContext(patch.object(b, "now"))
        self.unlock = self.enterContext(patch.object(b.s3, "unlock", return_value=("id", "key")))
        self.get = self.enterContext(patch.object(b.s3, "fetch_once", side_effect=self.deliver))
        self.enterContext(patch.object(archive, "START", date(2026, 12, 14)))

    def deliver(self, access, secret, *, day, sink):
        raw, digest = payload(day)
        sink.write(raw)
        return len(raw), digest

    def seed(self, *days):
        for day in days:
            raw, digest = payload(day)
            stamp = datetime(day.year, day.month, day.day, 16, tzinfo=UTC) + timedelta(days=1)
            archive.import_s3(self.root, day, io.BytesIO(raw), len(raw), digest,
                              archive.Transfer(stamp, stamp))

    def command(self, at, *args, expected=0):
        self.clock.return_value = at
        self.get.reset_mock()
        self.unlock.reset_mock()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = b.main(["--daily", "--archive-root", str(self.root),
                               "--ecfg", "fake.ecfg", *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, out.getvalue())
        days = [call.kwargs["day"] for call in self.get.call_args_list]
        if days:
            self.unlock.assert_called_once_with(Path("fake.ecfg"))
        else:
            self.unlock.assert_not_called()
        self.output = out.getvalue()
        return days

    def test_evening_in_new_york_after_utc_midnight_excludes_today(self):
        self.seed(archive.START, date(2026, 12, 15))
        at = datetime(2026, 12, 17, 0, 6, tzinfo=UTC)  # Dec 16, 19:06 ET
        self.assertEqual(self.command(at, "--fetch"), [])
        self.assertIn("NO_WORK", self.output)
        self.assertIn("Pending 0", self.output)

    def test_december_16_pending_preview_fetch_and_repeat(self):
        self.seed(archive.START, date(2026, 12, 15))
        day = date(2026, 12, 16)
        cutoff = datetime(2026, 12, 17, 16, tzinfo=UTC)  # 11 EST
        self.assertEqual(self.command(cutoff - timedelta(seconds=1), "--fetch"), [])
        self.assertIn("Pending 1", self.output)
        self.assertIn("2026-12-17 11:00 ET", self.output)
        self.assertIn(str(day), self.output)
        self.assertEqual(self.command(cutoff), [])
        self.assertIn("PLAN_ONLY", self.output)
        self.assertIn(str(day), self.output)
        self.assertFalse(archive.verified_dates(self.root, [day]))
        self.assertEqual(self.command(cutoff, "--fetch"), [day])
        self.assertEqual(archive.verified_dates(self.root, [day])[day]["rows"], 1)
        self.assertEqual(self.command(cutoff, "--fetch"), [])
        self.assertIn("NO_WORK", self.output)

    def test_daylight_saving_time_and_weekend(self):
        archive.START = date(2027, 6, 11)  # Friday
        cutoff = datetime(2027, 6, 12, 15, tzinfo=UTC)  # Saturday 11 EDT
        self.assertEqual(self.command(cutoff - timedelta(seconds=1), "--fetch"), [])
        self.assertEqual(self.command(cutoff, "--fetch"), [archive.START])
        self.assertEqual(self.command(cutoff + timedelta(days=2), "--fetch"), [])
        self.assertIn("Pending 0", self.output)

    def test_oldest_hole_first_then_early_close_and_monday(self):
        archive.START = date(2026, 12, 21)
        self.seed(archive.START, date(2026, 12, 23))
        at = datetime(2026, 12, 30, 20, tzinfo=UTC)
        self.assertEqual(self.command(at, "--fetch"), [date(2026, 12, 22)])
        self.assertEqual(self.command(at, "--fetch", "--max-files", "2"),
                         [date(2026, 12, 24), date(2026, 12, 28)])
        self.assertEqual(self.command(at, "--fetch"), [date(2026, 12, 29)])
        self.assertEqual(self.command(at, "--fetch"), [])
        report = archive.run(self.root, archive.START, date(2026, 12, 29), at)
        self.assertEqual(report["verified"], 6)

    def test_daily_rejects_explicit_dates_and_invalid_caps_before_unlock(self):
        at = datetime(2026, 12, 17, 16, tzinfo=UTC)
        for flag, value in (("--start", str(archive.START)), ("--through", "2026-12-16"),
                            ("--max-files", "0"), ("--max-files", "501")):
            with self.subTest(flag=flag, value=value):
                self.assertEqual(self.command(at, flag, value, "--fetch", expected=2), [])
        self.assertFalse(self.root.exists())

    def test_daily_checks_old_sizes_and_recent_digests_beyond_limit(self):
        # The first day is absent and due. Any damaged bundle must stop its GET.
        old, recent = date(2026, 12, 15), date(2026, 12, 23)
        self.seed(old, recent)
        at = datetime(2026, 12, 24, 20, tzinfo=UTC)
        self.assertEqual(self.command(at), [])
        self.assertIn("Receipt and size 2 | SHA-256 1", self.output)
        for day in (old, recent):
            path = next(self.root.rglob(f"{day}.csv.gz"))
            raw = path.read_bytes()
            damaged = raw[:-1] if day == old else raw[:-1] + bytes([raw[-1] ^ 1])
            path.write_bytes(damaged)
            with self.subTest(day=day):
                self.assertEqual(self.command(at, "--fetch", expected=2), [])
                self.assertIn(str(day), self.output)
                self.assertEqual(path.read_bytes(), damaged)
            path.write_bytes(raw)

    def test_retained_pilot_outside_recent_period_is_mandatory_and_hashed(self):
        day = archive.START
        at = datetime(2026, 12, 24, 20, tzinfo=UTC)
        raw, digest = payload(day)
        source = self.root.parent / f"{day}.csv.gz"
        source.write_bytes(raw)
        with patch.dict(archive.PILOTS, {day: digest}):
            self.assertEqual(self.command(at, "--fetch", expected=2), [])
            self.assertIn("Missing retained pilot", self.output)
            archive.run(self.root, day, day, at, local_file=source, import_sha256=digest)
            path = next(self.root.rglob(source.name))
            path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            self.assertEqual(self.command(at, "--fetch", expected=2), [])
            self.assertIn(str(day), self.output)
