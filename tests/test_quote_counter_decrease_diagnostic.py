"""Independent synthetic checks for the combined diagnostic."""
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mb_market_data.quote_counter_decrease_diagnostic import (
    AlertHistory, analyze_pairs, read_alert_history,
)
from mb_market_data.quote_daily_coverage import summarize_counter_rows
from test_quote_daily_coverage import row, OPEN, CLOSE


def sample(second, value, channel, *, start=None, provider=None):
    when = OPEN + timedelta(seconds=second)
    r = row(when, value,
            provider=OPEN+timedelta(seconds=provider) if provider is not None else when)
    r["channel"] = channel
    r["request_started_at_utc"] = (OPEN+timedelta(seconds=start if start is not None else second-.1)).isoformat()
    return r


class TestQuoteCounterDecreaseDiagnostic(unittest.TestCase):
    def test_late_overlap_older_provider_and_recovery(self):
        rows = [sample(3, 110, "hot", start=2, provider=2),
                sample(4, 100, "uni", start=1, provider=1),
                sample(5, 120, "hot", start=4.5, provider=5)]
        r = analyze_pairs(rows, OPEN, CLOSE, AlertHistory("missing"))
        self.assertEqual(r["valid_observations"], 3)
        self.assertEqual(r["decreasing"]["pairs"], summarize_counter_rows(rows, OPEN, CLOSE)["decreases"])
        self.assertEqual(r["other"]["pairs"], 1)
        d = r["drops"][0]
        self.assertEqual(d["drop_shares"], 10)
        self.assertTrue(d["flags"]["cross_channel_overlap"])
        self.assertTrue(d["flags"]["later_receipt_started_earlier"])
        self.assertTrue(d["flags"]["later_receipt_older_quote_time"])
        self.assertTrue(d["next_recovers_to_previous"])
        self.assertIsNone(d["flags"]["relevant_alert_transition_nearby"])

    def test_same_channel_nonoverlap_and_no_recovery(self):
        rows = [sample(3, 110, "hot"), sample(5, 100, "hot"), sample(7, 105, "hot")]
        r = analyze_pairs(rows, OPEN, CLOSE, AlertHistory("missing"))
        d = r["drops"][0]
        self.assertFalse(d["flags"]["request_overlap"])
        self.assertFalse(d["flags"]["cross_channel_overlap"])
        self.assertFalse(d["flags"]["later_receipt_started_earlier"])
        self.assertFalse(d["next_recovers_to_previous"])
        self.assertEqual(r["decreasing_channel_pairs"]["hot->hot"], 1)

    def test_missing_request_start_does_not_change_validity_gate(self):
        rows = [sample(3, 110, "hot"), sample(4, 100, "uni")]
        rows[1]["request_started_at_utc"] = None
        r = analyze_pairs(rows, OPEN, CLOSE, AlertHistory("missing"))
        self.assertEqual(r["decreasing"]["pairs"], 1)
        self.assertIsNone(r["drops"][0]["flags"]["cross_channel_overlap"])
        self.assertIsNone(r["drops"][0]["next"])

    def test_delayed_alert_and_unrelated_channel(self):
        rows = [sample(200, 110, "hot"), sample(201, 100, "uni")]
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"alerts.jsonl"
            records = [(0, {}), (195, {"focus:OVERDUE": "unrelated"}),
                       (291, {"focus:OVERDUE": "unrelated", "uni:OVERDUE": "late"})]
            p.write_text("\n".join(json.dumps({"at": (OPEN+timedelta(seconds=s)).isoformat(),
                                               "urgent": urgent}) for s, urgent in records), encoding="utf-8")
            r = analyze_pairs(rows, OPEN, CLOSE, read_alert_history(p))
        d = r["drops"][0]
        self.assertFalse(d["flags"]["relevant_alert_last_logged_active"])
        self.assertTrue(d["flags"]["relevant_alert_transition_nearby"])
        self.assertEqual(d["nearby_relevant_alert_changes"], 1)
        self.assertEqual(d["nearest_alert_changes"][0]["seconds_from_lower_receipt"], 90)

    def test_active_and_cleared_alert(self):
        rows = [sample(200, 110, "hot"), sample(201, 100, "uni")]
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"alerts.jsonl"
            records = [(0, {}), (20, {"monitor:OVERDUE": "slow"}),
                       (210, {})]
            p.write_text("\n".join(json.dumps({"at": (OPEN+timedelta(seconds=s)).isoformat(),
                                               "urgent": urgent}) for s, urgent in records), encoding="utf-8")
            r = analyze_pairs(rows, OPEN, CLOSE, read_alert_history(p))
        d = r["drops"][0]
        self.assertTrue(d["flags"]["relevant_alert_last_logged_active"])
        self.assertTrue(d["flags"]["relevant_alert_transition_nearby"])
        self.assertEqual(d["nearest_alert_changes"][0]["changed"]["monitor:OVERDUE"], ("slow", None))

    def test_missing_and_damaged_logs_are_unknown(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"alerts.jsonl"
            self.assertEqual(read_alert_history(p).status, "missing")
            p.write_text("", encoding="utf-8")
            self.assertEqual(read_alert_history(p).status, "empty")
            p.write_text("not json", encoding="utf-8")
            self.assertEqual(read_alert_history(p).status, "unreadable")

    def test_non_decreasing_control_group_uses_same_flags(self):
        rows = [sample(3, 100, "hot", start=2), sample(4, 110, "uni", start=1)]
        r = analyze_pairs(rows, OPEN, CLOSE, AlertHistory("missing"))
        self.assertEqual(r["decreasing"]["pairs"], 0)
        self.assertEqual(r["other"]["pairs"], 1)
        self.assertEqual(r["other"]["cross_channel_overlap_yes"], 1)
        self.assertEqual(r["other"]["cross_channel_overlap_known"], 1)


if __name__ == "__main__":
    unittest.main()
