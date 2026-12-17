"""Offline persistent index commands against disposable local archive bundles."""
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
import probe_bar_index as cli
from mb_market_data import minute_access as access, minute_archive as archive

FRIDAY, MONDAY = "2025-11-28", "2025-12-01"
BOTH = ("--start", FRIDAY, "--through", MONDAY)
BENCH = ("--benchmark", "--passes", "1", "--batch-size", "3")


class BarIndexCLITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "source files"
        self.index = self.work / "local copy" / "bars #1.sqlite3"
        self.connect = self.enterContext(patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")))

    def seed(self, *labels):
        for label in labels:
            day = date.fromisoformat(label)
            stamp = int(datetime(day.year, day.month, day.day, 10, tzinfo=archive.ET).timestamp())
            rows = [",".join(archive.HEADER)]
            for symbol in ("INTC", "MSFT", "NVDA", "SPY"):
                rows.append(f"{symbol},7.000001,8,9,10,7,{stamp * 10**9},2")
            data = gzip.compress(("\n".join(rows) + "\n").encode(), mtime=0)
            at = datetime(2026, 12, 16, 17, tzinfo=UTC)
            archive.import_s3(self.root, day, io.BytesIO(data), len(data),
                              hashlib.sha256(data).hexdigest(), archive.Transfer(at, at))

    def invoke(self, *flags, expected=0, write=False):
        def snapshot():
            base = self.root if write else self.work
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                    for p in base.rglob("*")}

        before = snapshot()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = cli.main(["--archive-root", str(self.root), "--index", str(self.index),
                                 *flags])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, out.getvalue())
        self.connect.assert_not_called()
        self.assertEqual(snapshot(), before)
        return out.getvalue()

    def test_default_preview_checks_ten_dates_without_creating_files(self):
        with patch.dict(archive.PILOTS, clear=True):
            self.seed(*(f"2026-12-{d:02d}" for d in (2, 3, 4, 7, 8, 9, 10, 11, 14, 15)))
            out = self.invoke()
            self.assertIn("PLAN_ONLY | Present 0 | Missing 10", out)
            self.assertIn("2026-12-02", out)
            self.assertIn("2026-12-15", out)

    def test_incremental_build_reopen_repeat_rebuild_and_benchmark(self):
        self.seed(FRIDAY, MONDAY)
        self.invoke("--start", FRIDAY, "--through", FRIDAY, "--build", write=True)
        self.assertTrue(self.index.is_file())
        self.invoke(*BOTH, "--verify", expected=2)
        self.assertIn("Added 1 | Reused 1", self.invoke(*BOTH, "--build", write=True))
        self.assertIn("Added 0 | Reused 2", self.invoke(*BOTH, "--build"))
        self.invoke("--rebuild", FRIDAY, write=True)
        self.invoke(*BOTH, "--verify")
        self.assertIn("PASS", self.invoke(*BOTH, *BENCH))

    def test_missing_source_or_index_and_damaged_original(self):
        self.seed(FRIDAY)
        self.invoke(*BOTH, "--build", expected=2)
        self.seed(MONDAY)
        self.invoke(*BOTH, "--verify", expected=2)
        self.invoke(*BOTH, *BENCH, expected=2)
        self.invoke("--rebuild", MONDAY, expected=2)
        self.invoke(*BOTH, "--build", write=True)
        path = next(self.root.rglob(f"{MONDAY}.csv.gz"))
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        for mode in ("--build", "--verify"):
            self.invoke(*BOTH, mode, expected=2)

    def test_cancellation_preserves_completed_day_and_run_resumes(self):
        self.seed(FRIDAY, MONDAY)
        original = access.group_day

        def interrupted(source):
            if str(source.day) == MONDAY:
                raise KeyboardInterrupt
            return original(source)

        with patch.object(access, "group_day", interrupted):
            self.invoke(*BOTH, "--build", expected=130, write=True)
        self.invoke("--start", FRIDAY, "--through", FRIDAY, "--verify")
        self.invoke(*BOTH, "--verify", expected=2)
        self.invoke(*BOTH, "--build", write=True)
        self.invoke(*BOTH, "--verify")

    def test_rejects_output_inside_source_tree_and_unrelated_files(self):
        self.seed(FRIDAY, MONDAY)
        self.index = self.root / "derived" / "bars.sqlite3"
        self.invoke(*BOTH, "--build", expected=2)
        self.index = self.work / "existing.sqlite3"
        self.index.write_bytes(b"unrelated data")
        self.invoke(*BOTH, "--build", expected=2)

    def test_invalid_actions_dates_and_budgets(self):
        self.seed(FRIDAY, MONDAY)
        self.invoke(*BOTH, "--build", write=True)
        for args in (("--build", "--verify"), ("--rebuild", FRIDAY),
                     ("--benchmark", "--passes", "0"), ("--benchmark", "--passes", "8"),
                     ("--benchmark", "--batch-size", "0"), ("--benchmark", "--batch-size", "501")):
            with self.subTest(args=args):
                self.invoke(*BOTH, *args, expected=2)
        self.invoke("--start", MONDAY, "--through", FRIDAY, "--build", expected=2)

    def test_benchmark_rejects_read_disagreement(self):
        self.seed(FRIDAY, MONDAY)
        self.invoke(*BOTH, "--build", write=True)
        original = access.read_gzip

        def altered(source, symbols):
            rows = original(source, symbols)
            target = next(data for data in rows.values() if data)
            target[0] = target[0]._replace(volume_micros=target[0].volume_micros + 1)
            return rows

        with patch.object(access, "read_gzip", altered):
            out = self.invoke(*BOTH, *BENCH, expected=2)
            self.assertIn("Result mismatch", out)
            self.assertNotIn("PASS", out)
