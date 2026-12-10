"""Offline endpoint-coverage diagnostic tests."""
from datetime import timedelta
import unittest

from mb_market_data.quote_daily_coverage import summarize_counter_rows
from test_volume_indicators import at

OPEN, CLOSE = at(9, 30), at(13, 0)


def row(when, value, *, provider=None, regular=None, scheduled=None, available=None,
        status="quote", realtime=1, identity=None):
    provider = provider or when
    regular = regular or provider
    return {
        "acquisition_id": identity or when.isoformat(),
        "channel": "hot", "scheduled_at_utc": (scheduled or when).isoformat(),
        "completed_at_utc": (available or when).isoformat(),
        "response_received_at_utc": when.isoformat(), "status": status,
        "realtime": realtime, "quote_total_volume": value,
        "quote_time_ms": int(provider.timestamp()*1000),
        "quote_trade_time_ms": int(provider.timestamp()*1000),
        "regular_market_trade_time_ms": int(regular.timestamp()*1000),
    }


class TestQuoteDailyCoverage(unittest.TestCase):
    def test_provisional_opening_and_short_close(self):
        rows = [row(OPEN+timedelta(seconds=1), 1000, provider=OPEN-timedelta(seconds=1),
                    regular=OPEN-timedelta(days=1)),
                row(CLOSE-timedelta(seconds=2), 2000)]
        result = summarize_counter_rows(rows, OPEN, CLOSE)
        self.assertEqual(result["samples"], 2)
        self.assertTrue(result["provisional_opening"])
        self.assertTrue(result["clean_5s_endpoints"])
        self.assertTrue(result["clean_35s_endpoints"])
        self.assertEqual(result["closing_lag_seconds"], 2)

    def test_postopen_provider_trade_not_provisional(self):
        result = summarize_counter_rows([row(OPEN+timedelta(seconds=1), 1000),
                                         row(CLOSE-timedelta(seconds=2), 2000)], OPEN, CLOSE)
        self.assertFalse(result["provisional_opening"])
        self.assertTrue(result["clean_5s_endpoints"])

    def test_looser_endpoint_count_is_only_diagnostic(self):
        result = summarize_counter_rows([row(OPEN+timedelta(seconds=2), 1000),
                                         row(CLOSE-timedelta(seconds=20), 2000)], OPEN, CLOSE)
        self.assertFalse(result["clean_5s_endpoints"])
        self.assertTrue(result["clean_35s_endpoints"])

    def test_decrease_and_conflict_disqualify_candidates(self):
        rows = [row(OPEN+timedelta(seconds=1), 1000),
                row(at(10, 0), 900, identity="a"),
                row(at(10, 0), 950, identity="b"),
                row(CLOSE-timedelta(seconds=1), 2000)]
        result = summarize_counter_rows(rows, OPEN, CLOSE)
        self.assertEqual(result["decreases"], 1)
        self.assertEqual(result["conflicts"], 1)
        self.assertFalse(result["clean_5s_endpoints"])
        self.assertFalse(result["clean_35s_endpoints"])

    def test_invalid_outside_session_and_unavailable_receipts_excluded(self):
        rows = [row(OPEN-timedelta(seconds=1), 1000),
                row(CLOSE, 1200),
                row(at(10, 0), None),
                row(at(10, 1), 1200, realtime=0),
                row(at(10, 2), 1200, status="timeout"),
                row(at(10, 3), 1200, scheduled=OPEN-timedelta(seconds=1)),
                row(at(10, 4), 1200, available=at(10, 3))]
        result = summarize_counter_rows(rows, OPEN, CLOSE)
        self.assertEqual(result["samples"], 0)
        self.assertFalse(result["clean_5s_endpoints"])
        self.assertIsNone(result["opening_lag_seconds"])
