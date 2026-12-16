"""Synthetic December 9 archive and in-memory HTTPS responses. No provider access."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
import gzip
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_minute_s3 as probe

PATH = "/flatfiles/us_stocks_sip/minute_aggs_v1/2026/12/2026-12-09.csv.gz"
SENSITIVE = "do-not-print-this"


class Response(io.BytesIO):
    def __init__(self, data, status=200, length=None):
        super().__init__(data)
        self.status = status
        self.length = length

    def getheader(self, name):
        assert name == "Content-Length"
        return self.length


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "minute archive"
        day = probe.DAY
        self.at = datetime(2026, 12, 17, tzinfo=UTC)
        self.data = gzip.compress(
            b"ticker,volume,open,close,high,low,window_start,transactions\n"
            b"EXAMPLE,125.000001,4,5,6,3,1796826600000000000,6\n", mtime=0)
        sha = hashlib.sha256(self.data).hexdigest()
        self.enterContext(patch.dict(probe.archive.PILOTS, {day: sha}))
        src = Path(tmp.name) / "2026-12-09.csv.gz"
        src.write_bytes(self.data)
        probe.archive.run(self.root, day, day, self.at, local_file=src, import_sha256=sha)
        clock = self.enterContext(patch.object(probe, "datetime"))
        clock.now.return_value = self.at
        self.unlock = self.enterContext(patch.object(probe, "unlock", return_value=("test", SENSITIVE)))
        self.https = self.enterContext(patch.object(probe.http.client, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.response = self.conn.getresponse
        self.response.return_value = Response(self.data, length=str(len(self.data)))

    def invoke(self, fetch=True):
        args = ["--archive-root", str(self.root), "--ecfg", "synthetic.ecfg"]
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = probe.main(args + (["--fetch"] if fetch else []))
        self.assertNotIn(SENSITIVE, out.getvalue())
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes())
                                  for p in self.root.rglob("*") if p.is_file()})
        return code, out.getvalue()

    def test_plan_does_not_unlock_or_request(self):
        rc, out = self.invoke(False)
        self.assertEqual(rc, 0)
        self.assertIn("PLAN_ONLY", out)
        self.assertIn(PATH, out)
        self.unlock.assert_not_called()
        self.https.assert_not_called()

    def test_missing_or_corrupt_source_stops_before_unlock(self):
        path = next(self.root.rglob("*.csv.gz"))
        path.write_bytes(b"bad")
        self.assertEqual(self.invoke()[0], 2)
        path.unlink()
        self.assertEqual(self.invoke()[0], 2)
        self.unlock.assert_not_called()
        self.https.assert_not_called()

    def test_failure_to_unlock_never_opens_connection(self):
        self.unlock.side_effect = ValueError(SENSITIVE)
        self.assertEqual(self.invoke()[0], 2)
        self.https.assert_not_called()

    def test_one_fixed_compressed_get(self):
        with patch.object(probe, "CHUNK", 7):
            rc, out = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("PASS", out)
        self.https.assert_called_once_with("files.massive.com", timeout=30)
        self.conn.request.assert_called_once()
        self.assertEqual(self.conn.request.call_args.args, ("GET", PATH))
        self.assertIn("Authorization", self.conn.request.call_args.kwargs["headers"])
        self.assertTrue(self.response.return_value.closed)
        self.conn.close.assert_called_once()

    def test_changed_same_length_data_is_review(self):
        self.response.return_value = Response(bytes(len(self.data)))
        rc, out = self.invoke()
        self.assertEqual(rc, 2)
        self.assertIn("differ", out)
        self.conn.request.assert_called_once()

    def test_http_errors_and_redirects_never_retry(self):
        for status in (206, 301, 307, 403, 404, 429, 500):
            with self.subTest(status=status):
                self.conn.reset_mock()
                self.response.return_value = Response(SENSITIVE.encode(), status=status)
                rc, out = self.invoke()
                self.assertEqual(rc, 2)
                self.assertIn(str(status), out)
                self.conn.request.assert_called_once()
                self.conn.close.assert_called_once()

    def test_transport_error_text_redacted(self):
        self.response.side_effect = TimeoutError(SENSITIVE)
        rc, out = self.invoke()
        self.assertEqual(rc, 2)
        self.assertIn("REVIEW", out)
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()

    def test_empty_truncated_invalid_and_excessive_lengths(self):
        with patch.object(probe, "LIMIT", 9):
            for body, length in ((b"", None), (b"x", "4"), (b"x", "junk"),
                                 (b"x", "10"), (b"0123456789", None)):
                with self.subTest(length=length), self.assertRaises(probe.Review):
                    probe.read_object(Response(body, length=length))
            self.assertEqual(probe.read_object(Response(b"x"))[0], 1)

    def test_vault_precedence(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(probe.Review):
                probe.vault_path(None)
            os.environ["MB_VAULT"] = "vault"
            self.assertEqual(probe.vault_path(None), Path("vault/secure_massive.ecfg"))
            os.environ["MB_MASSIVE_ECFG"] = "override.ecfg"
            self.assertEqual(probe.vault_path(None), Path("override.ecfg"))
            self.assertEqual(probe.vault_path(Path("chosen.ecfg")), Path("chosen.ecfg"))
