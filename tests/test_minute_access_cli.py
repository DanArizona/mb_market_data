"""Offline minute access CLI checks on disposable, verified source files."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime
import gzip
import hashlib
import io
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_minute_access as b
from mb_market_data import minute_archive as archive

DATES = ("2025-11-28", "2026-12-15")


class MinuteAccessCLITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "test archive"
        self.enterContext(patch.object(tempfile, "tempdir", str(self.work)))
        self.connect = self.enterContext(patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")))

    def seed(self, *dates):
        for label in dates:
            day = date.fromisoformat(label)
            stamp = datetime(day.year, day.month, day.day, 10, tzinfo=archive.ET)
            first = int(stamp.timestamp()) * 10**9
            rows = [",".join(archive.HEADER)]
            for symbol in ("MSFT", "INTC", "NVDA", "AAPL", "SPY"):
                for ns in (first, first + archive.MINUTE_NS):
                    rows.append(f"{symbol},12.000001,10,11,12,9,{ns},2")
            data = gzip.compress(("\n".join(rows) + "\n").encode(), mtime=0)
            at = datetime(2026, 12, 16, 17, tzinfo=UTC)
            archive.import_s3(self.root, day, io.BytesIO(data), len(data),
                              hashlib.sha256(data).hexdigest(), archive.Transfer(at, at))

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in self.work.rglob("*")}

    def invoke(self, *flags, dates=DATES, batch=3, passes=1, expected=0):
        before = self.snapshot()
        args = ["--archive-root", str(self.root), "--dates", *dates,
                "--batch-size", str(batch), "--passes", str(passes), *flags]
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = b.main(args)
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, out.getvalue())
        self.connect.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        return out.getvalue()

    def test_preview_and_same_size_damage(self):
        self.seed(*DATES)
        with patch.object(tempfile, "mkdtemp", side_effect=AssertionError("scratch allocated")):
            self.assertIn("PLAN_ONLY", self.invoke())
            path = next(self.root.rglob(f"{DATES[1]}.csv.gz"))
            raw = path.read_bytes()
            path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            self.invoke(expected=2)

    def test_run_cleans_up_and_preserves_sources(self):
        self.seed(*DATES)
        self.assertIn("PASS", self.invoke("--run"))

    def test_indexed_value_mismatch_stops_run_and_cleans_up(self):
        self.seed(*DATES)
        read = b.access.BlockStore.read

        def altered(store, source, symbols):
            result = read(store, source, symbols)
            rows = result[symbols[0]]
            rows[0] = rows[0]._replace(volume_micros=rows[0].volume_micros + 1)
            return result

        with patch.object(b.access.BlockStore, "read", altered):
            output = self.invoke("--run", expected=2)
        self.assertIn("REVIEW", output)
        self.assertIn("Result mismatch", output)
        self.assertNotIn("PASS", output)

    def test_missing_archive_and_missing_date(self):
        self.invoke("--run", expected=2)
        self.seed(DATES[0])
        self.invoke("--run", expected=2)

    def test_invalid_dates_and_budgets(self):
        saturday = "2025-11-29"
        self.seed(*DATES, saturday)
        for dates in (DATES[:1], DATES[::-1], DATES[:1] * 2, (saturday, DATES[1])):
            with self.subTest(dates=dates):
                self.invoke(dates=dates, expected=2)
        for flags in ({"batch": 0}, {"batch": 501}, {"passes": 0}, {"passes": 8}):
            with self.subTest(flags=flags):
                self.invoke(expected=2, **flags)
