"""Synthetic, offline checks for the isolated one-minute halt experiment."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
from probe_historical_halt_anchor import (
    ET, bundle_write, read_bundle, minute_bars, halt_report,
)
from mb_market_data.overlay_halts import OverlayHaltInterval


def et(h, m, s=0):
    return datetime(2026, 12, 4, h, m, s, tzinfo=ET)


def bar(t, close=15.8, volume=100):
    return {"datetime": int(t.timestamp() * 1000), "open": close,
            "high": close, "low": close, "close": close, "volume": volume}


class HistoricalHaltAnchorTests(unittest.TestCase):
    def test_missing_and_zero_minutes_stay_distinct(self):
        raw = [bar(et(10,31), 15), bar(et(10,32)), bar(et(10,34), volume=0),
               bar(et(10,35), volume=20), bar(et(10,37), 17.2)]
        bars, extra = minute_bars({"symbol":"GOVX","candles":raw}, "GOVX", et(9,30), et(16,0))
        halt = OverlayHaltInterval(et(10,32,24), et(10,37,24), "LUDP")
        quote = (et(10,33), "hot", 15.8, "Halted", int(et(10,32,23).timestamp()*1000))
        row = halt_report(halt, bars, [quote], et(16,0))
        one = row["one_minute"]
        self.assertEqual(one["candidate_price"], 15.8)
        self.assertEqual(one["fully_inside_minutes"], 4)
        self.assertEqual(len(one["missing_fully_inside_minutes"]), 2)
        self.assertEqual(one["flat_zero_volume_inside_count"], 1)
        self.assertEqual(len(one["positive_volume_inside"]), 1)
        self.assertTrue(one["candidate_matches_all_in_halt_quotes"])
        self.assertEqual(extra, 0)

    def test_bar_containing_resumption_rejected(self):
        bars, _ = minute_bars({"symbol":"GOVX","candles":[bar(et(10,31), 15),
                            bar(et(10,32), 99)]}, "GOVX", et(9,30), et(16,0))
        one = halt_report(OverlayHaltInterval(et(10,32,24), et(10,32,50), "LUDP"),
                          bars, [], et(16,0))["one_minute"]
        self.assertEqual(one["candidate_price"], 15)
        self.assertIn("preceding", one["candidate_kind"])

    def test_no_quote_is_not_synthesized(self):
        halt = OverlayHaltInterval(et(10,32,24), et(10,37,24), "LUDP")
        row = halt_report(halt, {}, [], et(16,0))
        self.assertIsNone(row["first_quote_during_halt"])
        self.assertIsNone(row["one_minute"]["candidate_price"])

    def test_boundary_and_duplicate_candles(self):
        payload = {"symbol":"GOVX","candles":[bar(et(9,29)),bar(et(9,30)),bar(et(16,0))]}
        bars, extra = minute_bars(payload, "GOVX", et(9,30), et(16,0))
        self.assertEqual(list(bars), [et(9,30)])
        self.assertEqual(extra, 2)
        payload["candles"].append(bar(et(9,30)))
        with self.assertRaises(ValueError):
            minute_bars(payload, "GOVX", et(9,30), et(16,0))

    def test_bundle_read_only_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "bundle"
            meta = {"kind":"test","symbol":"GOVX","session_date":"2026-12-04"}
            bundle_write(folder, {"raw.json":b"{}"}, meta)
            _, raw = read_bundle(folder, "test", "GOVX", date(2026,12,4), ("raw.json",))
            self.assertEqual(raw["raw.json"], b"{}")
            with self.assertRaises(FileExistsError):
                bundle_write(folder, {"raw.json":b"other"}, meta)
            (folder / "raw.json").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                read_bundle(folder, "test", "GOVX", date(2026,12,4), ("raw.json",))
