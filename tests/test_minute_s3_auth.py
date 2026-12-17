"""Offline signature and vault-boundary tests using only fabricated values."""
from datetime import UTC, datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_minute_s3 as p


ACCESS = "MASSIVE_S3_ACCESS_KEY_ID"
SECRET = "MASSIVE_S3_SECRET_ACCESS_KEY"
VALUES = {ACCESS: "EXAMPLEID", SECRET: "EXAMPLESECRET", "MASSIVE_API_KEY": "REST_ONLY"}
PASSWORD = "fictional-password"


class S3AuthTests(unittest.TestCase):
    def test_fixed_get_matches_botocore_1_45_1_reference(self):
        stamp = datetime(2026, 12, 16, 9, 1, 2, tzinfo=UTC)
        result = p.sign(VALUES[ACCESS], VALUES[SECRET], stamp)
        headers = {k.lower(): v for k, v in result.items()}
        self.assertEqual(headers["host"], "files.massive.com")
        self.assertEqual(headers["x-amz-date"], "20261216T090102Z")
        self.assertEqual(headers["x-amz-content-sha256"],
                         "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
        self.assertEqual(headers["authorization"], (
            "AWS4-HMAC-SHA256 Credential=EXAMPLEID/20261216/us-east-1/s3/aws4_request, "
            "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
            "Signature=9d886e66adffccfcdda3d609d5e8e832531a2612f3f6fb678952ee499b0ae58b"))
        self.assertNotIn(VALUES[SECRET], str(result))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "mock.ecfg"
        self.path.touch()
        self.prompt = self.enterContext(patch.object(p.getpass, "getpass", return_value=PASSWORD))
        self.reader = Mock(return_value=VALUES.copy())

    def test_only_s3_pair_returned_after_one_unlock(self):
        self.assertEqual(p.unlock(self.path, reader=self.reader), (VALUES[ACCESS], VALUES[SECRET]))
        self.prompt.assert_called_once()
        self.reader.assert_called_once_with(self.path, PASSWORD)

    def test_invalid_path_before_prompt(self):
        wrong = self.path.with_suffix(".txt")
        wrong.touch()
        for path in (wrong, self.path.with_name("missing.ecfg")):
            with self.subTest(path=path), self.assertRaises(p.Review):
                p.unlock(path, reader=self.reader)
        self.prompt.assert_not_called()
        self.reader.assert_not_called()

    def test_blank_password_stops_before_decryption(self):
        self.prompt.return_value = ""
        with self.assertRaisesRegex(p.Review, "Empty password"):
            p.unlock(self.path, reader=self.reader)
        self.reader.assert_not_called()

    def test_no_fallback_to_rest_or_malformed_fields(self):
        for field in (ACCESS, SECRET):
            for bad in (None, "", 12, "bad key", "tab\t", "nonascii\u00e9"):
                data = VALUES.copy()
                if bad is None:
                    del data[field]
                else:
                    data[field] = bad
                self.reader.return_value = data
                with self.subTest(field=field, bad=bad), self.assertRaises(p.Review):
                    p.unlock(self.path, reader=self.reader)

    def test_redacted_reader_failure(self):
        self.reader.side_effect = ValueError(str(VALUES) + PASSWORD)
        with self.assertRaises(p.Review) as caught:
            p.unlock(self.path, reader=self.reader)
        for token in (*VALUES.values(), PASSWORD):
            self.assertNotIn(token, str(caught.exception))

    def test_echo_warning_aborts_before_reader(self):
        def echo(*args, **kwargs):
            warnings.warn("would echo", p.getpass.GetPassWarning)
            return PASSWORD

        self.prompt.side_effect = echo
        with self.assertRaises(p.Review):
            p.unlock(self.path, reader=self.reader)
        self.reader.assert_not_called()
