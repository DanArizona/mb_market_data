"""Replay-causal quote-counter variants, independent of candle calculations."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_core import (
    QUOTE_COUNTER_VOLUME, QUOTE_COUNTER_TURNOVER,
    calculate_quote_counter_turnover, calculate_relative_regular_session_volume,
)
from test_volume_indicators import at, bar, evaluate, overlay, quote
from test_indicator_dashboard import history_baseline

OPEN = at(9, 30)
CLOSE = at(13, 0)


def sample(when, volume, *, provider=None, regular=None, shares=1000, realtime=1,
           status="quote", received=True, available=None, scheduled=None, identity=None):
    quote_time = provider if provider is not None else when
    reg_time = regular if regular is not None else quote_time
    point = quote(9, 30, shares, identifier=identity or when.isoformat(), status=status)
    return replace(
        point, available_at_utc=available or when,
        scheduled_at_utc=scheduled or when,
        response_received_at_utc=when if received else None,
        values={"quote_total_volume": volume, "shares_outstanding": shares,
                "realtime": realtime,
                "quote_time_ms": int(quote_time.timestamp()*1000),
                "quote_trade_time_ms": int(quote_time.timestamp()*1000),
                "regular_market_trade_time_ms": int(reg_time.timestamp()*1000)},
    )


def opening_sample(volume=1000):
    return sample(OPEN + timedelta(milliseconds=550), volume,
                  provider=OPEN-timedelta(milliseconds=20),
                  regular=OPEN-timedelta(days=1), scheduled=OPEN)


def evaluate_counter(points, cutoff=None, **kwargs):
    source = overlay(quotes=points, cutoff=cutoff or at(9, 45))
    return evaluate(source, **kwargs).quote_counter


class TestQuoteVolumeIndicators(unittest.TestCase):
    def test_provisional_opening_reference_and_realtime_turnover(self):
        first = opening_sample()
        result = evaluate_counter((first, sample(at(9, 31), 1300)))
        self.assertEqual(result.reference_kind, "provisional_opening")
        self.assertEqual(result.reference.value, 1000)
        self.assertEqual(result.latest.value, 1300)
        self.assertEqual(result.volume.value, 300)
        self.assertEqual(result.turnover.value, 30)
        self.assertEqual(result.volume.status, "ready")
        self.assertIn("unverified", result.volume.reason)
        self.assertEqual(result.turnover.dependencies, (QUOTE_COUNTER_VOLUME.definition_id,))
        self.assertEqual(result.turnover.definition_id, QUOTE_COUNTER_TURNOVER.definition_id)

    def test_postopen_first_trade_is_not_opening_reference(self):
        first = sample(OPEN + timedelta(milliseconds=550), 1000,
                       provider=OPEN + timedelta(milliseconds=18),
                       regular=OPEN + timedelta(milliseconds=34), scheduled=OPEN)
        result = evaluate_counter((first, sample(at(9, 31), 1400)))
        self.assertEqual(result.reference_kind, "first_observation")
        self.assertEqual(result.volume.value, 400)
        self.assertEqual(result.volume.status, "partial")
        self.assertIn("not full regular-session volume", result.volume.reason)

    def test_late_admission_uses_first_observation_only(self):
        result = evaluate_counter((sample(at(10, 13), 3162), sample(at(10, 25), 3184)), cutoff=at(10, 26))
        self.assertEqual(result.reference_kind, "first_observation")
        self.assertEqual(result.volume.value, 22)
        self.assertEqual(result.turnover.value, 2.2)
        self.assertEqual(result.reference.received_at_utc, at(10, 13))
        self.assertEqual(result.volume.status, "partial")

    def test_prior_day_last_trade_is_not_certified_opening_reference(self):
        first = opening_sample()
        values = dict(first.values)
        values["quote_trade_time_ms"] = int((OPEN-timedelta(days=1)).timestamp()*1000)
        result = evaluate_counter((replace(first, values=values), sample(at(9, 31), 1500)))
        self.assertEqual(result.reference_kind, "first_observation")

    def test_same_provider_trade_timestamp_can_still_advance_counter(self):
        t = at(9, 31)
        result = evaluate_counter((opening_sample(), sample(t, 1200),
                                   sample(at(9, 32), 1250, provider=t)))
        self.assertEqual(result.volume.value, 250)
        self.assertEqual(result.sample_count, 3)

    def test_decline_invalidates_even_if_later_value_recovers(self):
        result = evaluate_counter((opening_sample(), sample(at(9, 31), 1300),
                                   sample(at(9, 32), 1200), sample(at(9, 33), 1400)))
        self.assertEqual(result.decrease_count, 1)
        self.assertEqual(result.volume.status, "unavailable")
        self.assertIsNone(result.volume.value)
        self.assertIsNone(result.turnover.value)

    def test_conflicting_equal_receipt_invalidates(self):
        t = at(9, 31)
        result = evaluate_counter((opening_sample(), sample(t, 1300, identity="a"),
                                   sample(t, 1400, identity="b")))
        self.assertEqual(result.volume.status, "unavailable")

    def test_requires_receipt_valid_counter_and_realtime(self):
        result = evaluate_counter((sample(at(9, 31), 100, received=False),
                                   sample(at(9, 32), 200, realtime=0),
                                   sample(at(9, 33), -1),
                                   sample(at(9, 34), True)))
        self.assertIsNone(result.volume.value)
        self.assertEqual(result.volume.status, "unavailable")
        self.assertEqual(result.sample_count, 0)

    def test_failed_latest_observation_keeps_last_valid_value_labeled(self):
        result = evaluate_counter((opening_sample(), sample(at(9, 31), 1300),
                                   sample(at(9, 32), None, received=False, status="timeout")))
        self.assertEqual(result.volume.value, 300)
        self.assertEqual(result.volume.status, "partial")
        self.assertIn("last valid receipt", result.volume.reason)
        self.assertEqual(result.latest.received_at_utc, at(9, 31))

    def test_replay_cutoff_excludes_uncommitted_and_future_observations(self):
        first = opening_sample()
        later = sample(at(9, 31), 1500, available=at(9, 32))
        points = (first, later, sample(at(9, 33), 1800))
        before = evaluate_counter(points, cutoff=at(9, 31))
        after = evaluate_counter(points, cutoff=at(9, 32))
        self.assertEqual(before.volume.value, 0)
        self.assertEqual(after.volume.value, 500)
        self.assertEqual(evaluate_counter(points, cutoff=at(9, 31)), before)

    def test_preopen_and_postclose_quotes_are_not_substituted(self):
        result = evaluate_counter((sample(at(9, 25), 800), opening_sample(),
                                   sample(at(12, 59), 1400), sample(at(13, 1), 2000)),
                                  cutoff=at(13, 5))
        self.assertEqual(result.reference.value, 1000)
        self.assertEqual(result.latest.value, 1400)
        self.assertEqual(result.volume.value, 400)

    def test_invalid_shares_does_not_hide_valid_counter(self):
        result = evaluate_counter((opening_sample(), sample(at(9, 31), 1300, shares=0)))
        self.assertEqual(result.volume.value, 300)
        self.assertIsNone(result.turnover.value)

    def test_candle_indicator_and_ratio_keep_original_basis(self):
        baseline = history_baseline("TEST")
        source = overlay([bar(9, 30, 100)], quotes=(opening_sample(), sample(at(9, 34), 1400)))
        snapshot = evaluate(source, baseline=baseline)
        self.assertEqual(snapshot.volume.value, 100)
        self.assertEqual(snapshot.relative_volume.value, 2)
        self.assertEqual(snapshot.quote_counter.volume.value, 400)
        with self.assertRaises(ValueError):
            calculate_relative_regular_session_volume(snapshot.quote_counter.volume, 50,
                                                       baseline_through_utc=at(9, 35))
        with self.assertRaises(ValueError):
            calculate_quote_counter_turnover(snapshot.volume, 1000)


if __name__ == "__main__":
    unittest.main()
