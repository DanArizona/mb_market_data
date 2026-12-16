"""Offline checks of the bounded minute batch using synthetic compressed bytes."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime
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
import probe_minute_batch as batch
from mb_market_data import minute_archive as archive

TRIAL = batch.DAYS
FIRST, SECOND = date(2024, 12, 16), date(2025, 11, 28)
NOW = datetime(2026, 12, 16, 15, tzinfo=UTC)
SECRET = "synthetic-do-not-log"


def original(day):
    start = int(datetime(day.year, day.month, day.day, 9, 30, tzinfo=archive.ET).timestamp())
    text = "ticker,volume,open,close,high,low,window_start,transactions\n"
    for i in range(210 if day == SECOND else 390):
        text += f"TEST,25.000001,4,5,6,3,{(start + 60 * i) * 10**9},7\n"
    return gzip.compress(text.encode(), mtime=0)


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "minute archive"
        self.enterContext(patch.object(batch, "now", return_value=NOW))
        self.enterContext(patch.object(batch, "DAYS", (FIRST, SECOND)))
        self.unlock = self.enterContext(patch.object(batch.s3, "unlock", return_value=("id", SECRET)))
        self.get = self.enterContext(patch.object(batch.s3, "fetch_once", side_effect=self.deliver))
        self.raw = {d: original(d) for d in (FIRST, SECOND)}

    def deliver(self, access, secret, *, day, sink):
        data = self.raw[day]
        if isinstance(data, Exception):
            raise data
        sink.write(data)
        return len(data), hashlib.sha256(data).hexdigest()

    def invoke(self, fetch=True):
        args = ["--archive-root", str(self.root)]
        if fetch:
            args.extend(["--fetch", "--ecfg", "fake.ecfg"])
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = batch.main(args)
        self.assertNotIn(SECRET, out.getvalue())
        self.output = out.getvalue()
        return code

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*") if p.is_file()}

    def test_plan_never_creates_files_or_unlocks(self):
        self.assertEqual(self.invoke(False), 0)
        self.assertFalse(self.root.exists())
        self.unlock.assert_not_called()
        self.get.assert_not_called()

    def test_import_reverify_and_repeat_without_unlock(self):
        self.assertEqual(self.invoke(), 0)
        self.unlock.assert_called_once()
        self.assertEqual([c.kwargs["day"] for c in self.get.call_args_list], [FIRST, SECOND])
        for day in (FIRST, SECOND):
            path = next(self.root.rglob(f"{day}.csv.gz"))
            self.assertEqual(path.read_bytes(), self.raw[day])
            receipt = json.loads(path.with_name("receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["object_key"], archive.object_key(day))
            self.assertEqual(receipt["origin"], "massive-s3")
            for field in ("requested_at_utc", "provider_received_at_utc"):
                self.assertEqual(datetime.fromisoformat(receipt[field]), NOW)
            self.assertNotIn(SECRET, str(receipt))
            self.assertEqual(archive.run(self.root, day, day, NOW)["verified"], 1)
        before = self.snapshot()
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.snapshot(), before)
        self.unlock.assert_called_once()
        self.assertEqual(self.get.call_count, 2)

    def test_http_failure_preserves_first_and_resumes_only_second(self):
        self.raw[SECOND] = batch.s3.Review("HTTP 403")
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(archive.run(self.root, FIRST, FIRST, NOW)["verified"], 1)
        self.assertFalse(list(self.root.rglob(f"{SECOND}.csv.gz")))
        saved = self.snapshot()
        self.raw[SECOND] = original(SECOND)
        self.get.reset_mock()
        self.assertEqual(self.invoke(), 0)
        self.get.assert_called_once()
        self.assertEqual(self.get.call_args.kwargs["day"], SECOND)
        for path, state in saved.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), state)

    def test_invalid_transfers_stop_without_publication(self):
        for fault in ("size", "digest", "gzip", "date", "transport"):
            def faulty(*args, **kwargs):
                if fault == "transport":
                    raise TimeoutError(SECRET)
                data = {"gzip": b"bad", "date": self.raw[SECOND]}.get(fault, self.raw[FIRST])
                kwargs["sink"].write(data)
                digest = hashlib.sha256(data).hexdigest()
                return len(data) + (fault == "size"), "0" * 64 if fault == "digest" else digest

            with self.subTest(fault=fault):
                self.get.reset_mock()
                self.get.side_effect = faulty
                self.assertEqual(self.invoke(), 2)
                self.get.assert_called_once()
                self.assertEqual(self.snapshot(), {})

    def test_corruption_blocks_unlock_even_if_earlier_date_missing(self):
        with patch.object(batch, "DAYS", (SECOND,)):
            self.assertEqual(self.invoke(), 0)
        next(self.root.rglob(f"{SECOND}.csv.gz")).write_bytes(b"corrupt")
        before = self.snapshot()
        self.get.reset_mock()
        self.unlock.reset_mock()
        self.assertEqual(self.invoke(), 2)
        self.assertIn(f"{SECOND} failed local verification", self.output)
        self.unlock.assert_not_called()
        self.get.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_preserve_existing_pilot_receipt_and_refuse_missing_pilot(self):
        pilot = date(2026, 12, 4)
        path = self.root.parent / f"{pilot}.csv.gz"
        path.write_bytes(original(pilot))
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch.dict(archive.PILOTS, {pilot: sha}), patch.object(batch, "DAYS", (FIRST, pilot)):
            self.assertEqual(self.invoke(), 2)
            self.unlock.assert_not_called()
            self.get.assert_not_called()
            archive.run(self.root, pilot, pilot, NOW, local_file=path, import_sha256=sha)
            saved = self.snapshot()
            self.assertEqual(self.invoke(), 0)
            self.get.assert_called_once()
            self.assertEqual(self.get.call_args.kwargs["day"], FIRST)
            for p, state in saved.items():
                self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), state)

    def test_default_trial_dates_plan_fetch_and_read_only_repeat(self):
        # Temporarily restore the actual trial definition and both pilot dates.
        with patch.object(batch, "DAYS", TRIAL):
            self.assertEqual(TRIAL, (FIRST, SECOND, date(2026, 12, 4),
                                    date(2026, 12, 7), date(2026, 12, 9)))
            for d in TRIAL:
                self.raw[d] = original(d)
            pins = {d: hashlib.sha256(self.raw[d]).hexdigest() for d in archive.PILOTS}
            with patch.dict(archive.PILOTS, pins):
                for d, sha in pins.items():
                    path = self.root.parent / f"{d}.csv.gz"
                    path.write_bytes(self.raw[d])
                    archive.run(self.root, d, d, NOW, local_file=path, import_sha256=sha)
                self.assertEqual(self.invoke(False), 0)
                self.assertIn("Verified 2/5 | Missing 3", self.output)
                self.assertIn("2025-11-28 | early close", self.output)
                self.unlock.assert_not_called()
                self.assertEqual(self.invoke(), 0)
                self.assertIn("Verified 5/5 | Imported 3 | Reused 2 | GETs 3", self.output)
                self.assertEqual([c.kwargs["day"] for c in self.get.call_args_list],
                                 [FIRST, SECOND, date(2026, 12, 7)])
                self.assertEqual(self.invoke(False), 0)
                self.assertIn("Verified 5/5 | Missing 0", self.output)
                self.assertEqual(self.invoke(), 0)
                self.assertEqual(self.get.call_count, 3)
                self.unlock.assert_called_once()
                full = archive.run(self.root, FIRST, date(2026, 12, 15), NOW)
                self.assertEqual((full["verified"], full["missing"], full["pending"]),
                                 (5, 495, 1))

    def test_changed_receipt_fields_block_even_a_partial_restart(self):
        with patch.object(batch, "DAYS", (SECOND,)):
            self.assertEqual(self.invoke(), 0)
        self.unlock.reset_mock()
        self.get.reset_mock()
        path = next(self.root.rglob("receipt.json"))
        saved = json.loads(path.read_text(encoding="utf-8"))
        for key, bad in (("host", "other.example"), ("bucket", "wrong"),
                         ("object_key", archive.object_key(FIRST)), ("http_status", 206),
                         ("requested_at_utc", None), ("provider_received_at_utc", "invalid"),
                         ("requested_at_utc", "2026-12-16T15:01:00+00:00"),
                         ("requested_at_utc", "2026-12-16T14:00:00")):
            with self.subTest(field=key, bad=bad):
                path.write_text(json.dumps({**saved, key: bad}), encoding="utf-8")
                self.assertEqual(self.invoke(), 2)
                self.unlock.assert_not_called()
                self.get.assert_not_called()

    def test_interruption_before_second_publication_preserves_first(self):
        def interrupted(*args, **kwargs):
            if kwargs["day"] == SECOND:
                kwargs["sink"].write(b"partial")
                raise KeyboardInterrupt
            return self.deliver(*args, **kwargs)
        self.get.side_effect = interrupted
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(len(self.snapshot()), 2)
        self.assertEqual(archive.run(self.root, FIRST, FIRST, NOW)["verified"], 1)
        self.assertFalse(list(self.root.rglob(f"{SECOND}.csv.gz")))

    def test_guardrails_before_unlock(self):
        for dates in ((FIRST, FIRST), (date(2026, 12, 5),), (date(2026, 12, 15),),
                      (FIRST, SECOND, date(2026, 12, 7), date(2026, 12, 8))):
            with self.subTest(days=dates), patch.object(batch, "DAYS", dates):
                self.assertEqual(self.invoke(), 2)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            batch.main(["--fet"])
        self.unlock.assert_not_called()
        self.get.assert_not_called()
        self.assertFalse(self.root.exists())


class TransportTests(unittest.TestCase):
    def test_oldest_path_and_signature_match_botocore_1_45_1(self):
        source = original(FIRST)
        class Response(io.BytesIO):
            status = 200

            def getheader(self, name):
                assert name == "Content-Length"
                return str(len(source))

        s3 = batch.s3
        with (patch.object(s3.http.client, "HTTPSConnection") as factory,
              patch.object(s3, "datetime") as clock, patch.object(s3, "CHUNK", 13)):
            clock.now.return_value = datetime(2026, 12, 16, 9, 1, 2, tzinfo=UTC)
            conn = factory.return_value
            conn.getresponse.return_value = Response(source)
            buf = io.BytesIO()
            result = s3.fetch_once("EXAMPLEID", "EXAMPLESECRET", day=FIRST, sink=buf)
            self.assertEqual(buf.getvalue(), source)
            self.assertEqual(result, (len(source), hashlib.sha256(source).hexdigest()))
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args,
                             ("GET", "/flatfiles/us_stocks_sip/minute_aggs_v1/2024/12/2024-12-16.csv.gz"))
            sig = conn.request.call_args.kwargs["headers"]["Authorization"].split("Signature=")[1]
            self.assertEqual(sig, "77de2d708cef2939162abddbd9350b2c0095e1b73d28ece8e6eb87d094b1cc6e")
            conn.close.assert_called_once()

    def test_short_sink_write_and_non_date_path_rejected(self):
        from unittest.mock import Mock
        response = Mock(status=200)
        response.getheader.return_value = "3"
        response.read.side_effect = [b"abc", b""]
        sink = Mock()
        sink.write.return_value = 1
        with self.assertRaises(batch.s3.Review):
            batch.s3.read_object(response, sink=sink)
        with self.assertRaises(batch.s3.Review):
            batch.s3.object_path("2026-12-15?redirect=bad")
