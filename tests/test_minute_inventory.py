"""Digest-only resume checks and full offline verification on synthetic files."""
from datetime import UTC, date, datetime
import gzip
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import minute_archive as archive

DAY = date(2024, 12, 16)
NOW = datetime(2026, 12, 16, 9, tzinfo=UTC)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "archive"
        ns = int(datetime(2024, 12, 16, 15, tzinfo=UTC).timestamp()) * 10**9
        raw = gzip.compress((",".join(archive.HEADER) +
                             f"\nSAMPLE,2.5,1,1,1,1,{ns},1\n").encode(), mtime=0)
        self.sha = hashlib.sha256(raw).hexdigest()
        self.stats = archive.import_s3(self.root, DAY, BytesIO(raw), len(raw), self.sha,
                                       archive.Transfer(NOW, NOW))
        self.receipt = next(self.root.rglob("receipt.json"))
        self.saved = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.path = self.receipt.with_name(f"{DAY}.csv.gz")

    def test_resume_returns_staged_stats_without_gzip(self):
        with patch.object(archive.gzip, "open", side_effect=AssertionError("unexpected scan")):
            checked = archive.verified_dates(self.root, [DAY], full=False)
        self.assertEqual(checked, {DAY: self.stats})
        self.assertEqual(checked, archive.verified_dates(self.root, [DAY]))

    def test_resume_hashes_bytes_even_if_size_unchanged(self):
        data = self.path.read_bytes()
        self.path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        # An older daily inventory entry intentionally makes no digest claim.
        self.assertEqual(archive.inventory_size(self.root, DAY), len(data))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.verified_dates(self.root, [DAY], full=False)

    def test_inventory_distinguishes_absent_and_incomplete_bundles(self):
        self.assertIsNone(archive.inventory_size(self.root, date(2024, 12, 17)))
        with patch.object(archive, "_check_digest", side_effect=AssertionError("hashed")):
            self.assertEqual(archive.inventory_size(self.root, DAY), self.stats["bytes"])
        self.path.unlink()
        with self.assertRaises(ValueError):
            archive.inventory_size(self.root, DAY)
        self.path.mkdir()
        with self.assertRaises(ValueError):
            archive.inventory_size(self.root, DAY)
        self.receipt.unlink()
        with self.assertRaises(ValueError):
            archive.inventory_size(self.root, DAY)

    def test_inventory_checks_digest_format_and_receipt_identity(self):
        for field, value in (("sha256", "0" * 63), ("sha256", "Z" * 64), ("sha256", 0),
                             ("bytes", 1), ("trade_date", "2024-12-17"), ("rows", -1),
                             ("bucket", "wrong"), ("origin", "retained-pilot")):
            self.receipt.write_text(json.dumps({**self.saved, field: value}), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(ValueError):
                archive.inventory_size(self.root, DAY)

    def test_resume_checks_receipt_metadata(self):
        for key, bad in (("rows", 0), ("rows", 1.0), ("tickers", True), ("tickers", 2),
                         ("overnight_rows", -1), ("overnight_rows", 1), ("bytes", 1),
                         ("sha256", None), ("adjusted", 0), ("object_key", "other"),
                         ("imported_at_utc", "2026-12-16T09:00:00"),
                         ("provider_received_at_utc", "2026-12-16T08:59:00+00:00")):
            self.receipt.write_text(json.dumps({**self.saved, key: bad}), encoding="utf-8")
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                archive.verified_dates(self.root, [DAY], full=False)

    def test_default_and_offline_plan_recount_even_plausible_counts(self):
        self.receipt.write_text(json.dumps({**self.saved, "rows": 2}), encoding="utf-8")
        self.assertEqual(archive.verified_dates(self.root, [DAY], full=False)[DAY]["rows"], 2)
        with self.assertRaises(ValueError):
            archive.verified_dates(self.root, [DAY])
        with self.assertRaises(ValueError):
            archive.run(self.root, DAY, DAY, NOW)

    def test_pilot_pin_is_independent_of_local_receipt(self):
        source = self.root.parent / self.path.name
        source.write_bytes(self.path.read_bytes())
        pilots = self.root.parent / "pilots"
        with patch.dict(archive.PILOTS, {DAY: self.sha}):
            archive.run(pilots, DAY, DAY, NOW, local_file=source, import_sha256=self.sha)
            self.assertEqual(archive.verified_dates(pilots, [DAY], full=False)[DAY], self.stats)
            archive.PILOTS[DAY] = "0" * 64
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                archive.verified_dates(pilots, [DAY], full=False)
