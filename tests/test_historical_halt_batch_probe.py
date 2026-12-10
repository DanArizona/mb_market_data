"""Synthetic tests for the historical halt batch; no real provider calls."""
from datetime import date, datetime
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
from probe_historical_halt_batch import (
    ET, normalize_symbols, shared_nasdaq, read_minutes, compare_symbol,
    fetch_missing, request_minute, bundle_write,
)
from mb_market_data.overlay_halts import OverlayHaltInterval

DAY = date(2026, 12, 4)


def et(hour, minute, second=0):
    return datetime(2026, 12, 4, hour, minute, second, tzinfo=ET)


class BatchTests(unittest.TestCase):
    def test_symbols_bounded_and_distinct(self):
        self.assertEqual(normalize_symbols([" agxi ", "GSIW"]), ("AGXI", "GSIW"))
        for bad in ([], ["AGXI", "agxi"], ["A", "B", "C", "D", "E", "F"], [".."]):
            with self.assertRaises(ValueError):
                normalize_symbols(bad)

    def test_reuse_complete_govx_nasdaq_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "nasdaq"
            rows = [{"symbol":"GOVX"}, {"symbol":"AGXI"}]
            bundle_write(folder, {"raw.xml":b"<rss/>", "normalized.json":json.dumps(rows).encode()},
                         {"kind":"nasdaq-historical-v1", "symbol":"GOVX",
                          "session_date":str(DAY), "records":2})
            path, count, origin = shared_nasdaq(folder, DAY)
            self.assertEqual((count, origin), (2, "GOVX"))
            self.assertEqual(json.loads(path.read_text()), rows)
            (folder / "normalized.json").write_text("[]")
            with self.assertRaises(ValueError):
                shared_nasdaq(folder, DAY)

    def test_missing_quotes_are_not_mismatches(self):
        halt = OverlayHaltInterval(et(11,32,20), et(11,37,20), "LUDP")
        bars = {et(11,32): {"start_et":et(11,32).isoformat(), "open":8,
                             "high":8, "low":8, "close":8, "volume":50}}
        summary, _ = compare_symbol("AGXI", [halt], [], [], bars, 0, et(9,30), et(16,0))
        self.assertEqual(summary["halts_without_quotes"], 1)
        self.assertEqual(summary["start_minute_comparable_halts"], 0)
        self.assertEqual(summary["start_minute_mismatch_halts"], [])
        self.assertEqual(summary["regular_volume_as_returned"], 50)
        quote = (et(11,33), "hot", 8.0, "Halted", int(et(11,32,19).timestamp()*1000))
        summary, _ = compare_symbol("AGXI", [halt], [], [quote], bars, 0, et(9,30), et(16,0))
        self.assertEqual(summary["start_minute_matched_all_quotes"], 1)
        self.assertEqual(summary["start_minute_quotes_corroborating"], 1)

    def test_empty_retained_payload_distinct_from_missing_evidence(self):
        halt = OverlayHaltInterval(et(11,32,20), et(11,37,20), "LUDP")
        absent, _ = compare_symbol("AGXI", [halt], [], [], None, None, et(9,30), et(16,0))
        empty, _ = compare_symbol("AGXI", [halt], [], [], {}, 0, et(9,30), et(16,0))
        self.assertEqual(absent["minute_evidence"], "not acquired")
        self.assertEqual(empty["minute_evidence"], "empty")
        self.assertEqual(empty["halts_with_candidate"], 0)

    def test_request_preserves_raw_and_reuses_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "minute"
            raw = b'{"symbol":"AGXI","candles":[]}'
            client = Mock()
            client.price_history.return_value = Mock(ok=True, status_code=200, content=raw)
            result = request_minute(client, folder, "AGXI", DAY, et(0,0), et(16,0))
            self.assertEqual(result["status"], "saved")
            client.price_history.assert_called_once()
            self.assertEqual(client.price_history.call_args.kwargs["frequency"], 1)
            self.assertEqual((folder / "price_history_raw.json").read_bytes(), raw)
            self.assertEqual(read_minutes(folder,"AGXI",DAY,et(0,0),et(16,0)), ({}, 0))
            with self.assertRaises(FileExistsError):
                request_minute(client, folder, "AGXI", DAY, et(0,0), et(16,0))
            self.assertEqual(client.price_history.call_count, 1)

    def test_batch_stops_on_rate_limit_without_retry(self):
        pending = [(s, Path(s)) for s in ("GSIW","AGXI","NTHI")]
        with patch("probe_historical_halt_batch.request_minute", side_effect=[
            {"symbol":"GSIW","status":"saved","http_status":200},
            {"symbol":"AGXI","status":"http_error","http_status":429},
        ]) as request:
            results = fetch_missing(Mock(), pending, DAY, et(0,0), et(16,0), pause=lambda _: None)
        self.assertEqual(request.call_count, 2)
        self.assertEqual([r["symbol"] for r in results], ["GSIW","AGXI"])


if __name__ == "__main__":
    unittest.main()
