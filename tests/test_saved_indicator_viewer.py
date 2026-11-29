"""Resolve saved indicator inputs without fetching or modifying market data."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
from view_saved_volume_indicators import saved_viewer_arguments
from mb_market_data.overlay_live_ohlcv import LiveOHLCVError, publish_live_ohlcv
from test_overlay_live_ohlcv import DAY, StubClient, acquisition, raw_candle


class TestSavedIndicatorViewer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "output" / "daily_session" / str(DAY)
        self.state.mkdir(parents=True)
        self.plan_file = self.state / "plan.json"
        self.journal = self.root / "output" / f"quote_observation_journal_v2_api_opening_{DAY}" / f"{DAY}.sqlite3"
        self.journal.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute("PRAGMA user_version=2")
            db.execute("CREATE TABLE store_identity (singleton INTEGER, schema_version INTEGER, session_date TEXT, membership_contract TEXT)")
            db.execute("INSERT INTO store_identity VALUES (1,2,?,'nested-uni-focus-hot-v1')", (str(DAY),))
        self.evidence = self.root / "candles"
        self.plan = {
            "contract": "one-unlock-daily-flow-v1", "session_date": str(DAY),
            "data_root": str(self.root), "state_root": str(self.state),
            "journal": str(self.journal),
            "opens_at": f"{DAY}T09:30:00-05:00", "closes_at": f"{DAY}T16:00:00-05:00",
            "overlay_ohlcv_evidence_root": str(self.evidence),
        }
        self.plan_file.write_text(json.dumps(self.plan), encoding="utf-8")
        client = StubClient({"symbol": "TEST", "candles": [raw_candle(9, 30, 111)]})
        self.first = publish_live_ohlcv(self.evidence, acquisition(client, 9, 37))

    def test_newest_matching_bundle_selected_and_evidence_unchanged(self):
        client = StubClient({"symbol": "TEST", "candles": [raw_candle(9, 30, 111), raw_candle(9, 35, 222)]})
        second = publish_live_ohlcv(self.evidence, acquisition(client, 9, 42))
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        args = saved_viewer_arguments(self.plan_file, "test", 8054)
        self.assertEqual(args[0], str(self.journal))
        self.assertEqual(args[args.index("--observation-overlay-cache") + 1], str(second / "ohlcv_cache.json"))
        self.assertNotIn("--real-time-data-root", args)
        self.assertNotIn("--enable-ohlcv-selection", args)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_missing_symbol_is_unavailable_without_creating_files(self):
        before = set(self.root.rglob("*"))
        with self.assertRaisesRegex(ValueError, "No saved five-minute candles"):
            saved_viewer_arguments(self.plan_file, "MSFT", 8054)
        self.assertEqual(before, set(self.root.rglob("*")))

    def test_tampered_saved_raw_response_is_rejected(self):
        (self.first / "price_history_raw.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(LiveOHLCVError, "provenance/identity"):
            saved_viewer_arguments(self.plan_file, "TEST", 8054)


if __name__ == "__main__":
    unittest.main()
