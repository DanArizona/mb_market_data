"""Saved schedule identity and early-close behavior, without calendar/network."""
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from mb_market_data.indicator_session import (
    load_indicator_history_reader, load_indicator_session_bounds,
)


DAY = date(2026, 11, 27)
ET = ZoneInfo("America/New_York")


class TestIndicatorSession(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.journal = Path(self.temp.name) / "output" / f"quote_observation_journal_v2_api_opening_{DAY}" / f"{DAY}.sqlite3"
        self.plan_path = self.journal.parent.parent / "daily_session" / str(DAY) / "plan.json"
        self.plan_path.parent.mkdir(parents=True)
        self.plan = {
            "contract": "one-unlock-daily-flow-v1", "session_date": str(DAY),
            "journal": str(self.journal),
            "opens_at": "2026-11-27T09:30:00-05:00",
            "closes_at": "2026-11-27T13:00:00-05:00",
        }

    def save(self):
        self.plan_path.write_text(json.dumps(self.plan), encoding="utf-8")

    def test_early_close_comes_from_saved_plan_and_is_read_only(self):
        self.save()
        before = self.plan_path.read_bytes()
        self.assertEqual(load_indicator_session_bounds(self.journal, DAY), (
            datetime(2026, 11, 27, 9, 30, tzinfo=ET),
            datetime(2026, 11, 27, 13, 0, tzinfo=ET),
        ))
        self.assertEqual(before, self.plan_path.read_bytes())
        self.assertFalse(self.journal.exists())

    def test_missing_or_malformed_plan_does_not_break_chart_launch(self):
        self.assertIsNone(load_indicator_session_bounds(self.journal, DAY))
        for payload in ('{broken', '[]', 'null'):
            with self.subTest(payload=payload):
                self.plan_path.write_text(payload, encoding="utf-8")
                self.assertIsNone(load_indicator_session_bounds(self.journal, DAY))

    def test_other_journal_or_session_cannot_supply_bounds(self):
        for change in (
            {"journal": str(self.journal.with_name("other.sqlite3"))},
            {"session_date": "2026-11-25"},
            {"contract": "unknown"}, {"journal": None},
        ):
            with self.subTest(change=change):
                original = self.plan.copy()
                self.plan.update(change)
                self.save()
                self.assertIsNone(load_indicator_session_bounds(self.journal, DAY))
                self.plan = original

    def test_naive_cross_day_reversed_or_unaligned_bounds_are_unavailable(self):
        for close in (
            "2026-11-27T13:00:00", "2026-11-28T13:00:00-05:00",
            "2026-11-27T09:25:00-05:00", "2026-11-27T13:01:00-05:00", None,
        ):
            with self.subTest(close=close):
                self.plan["closes_at"] = close
                self.save()
                self.assertIsNone(load_indicator_session_bounds(self.journal, DAY))

    def test_history_reader_uses_shared_plan_root_without_creating_storage(self):
        self.plan["data_root"] = self.temp.name
        self.save()
        before = self.plan_path.read_bytes()
        lookup = load_indicator_history_reader(self.journal, DAY)
        self.assertIsNotNone(lookup)
        self.assertIsNone(lookup("MSFT", DAY))
        self.assertFalse((Path(self.temp.name) / "history").exists())
        self.assertFalse(self.journal.exists())
        self.assertEqual(before, self.plan_path.read_bytes())

    def test_history_root_must_belong_to_the_exact_matched_session(self):
        for data_root in (None, "", str(Path(self.temp.name) / "another-market-root")):
            with self.subTest(data_root=data_root):
                self.plan["data_root"] = data_root
                self.save()
                self.assertIsNone(load_indicator_history_reader(self.journal, DAY))
        self.plan["data_root"] = self.temp.name
        self.plan["journal"] = str(self.journal.with_name("other.sqlite3"))
        self.save()
        self.assertIsNone(load_indicator_history_reader(self.journal, DAY))


if __name__ == "__main__":
    unittest.main()
