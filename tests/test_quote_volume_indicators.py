"""Replay-causal quote-counter variants, independent of candle calculations."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_core import (
    QUOTE_COUNTER_VOLUME, QUOTE_COUNTER_TURNOVER,
    calculate_quote_counter_turnover, calculate_relative_regular_session_volume,
)
from test_volume_indicators import at, bar, evaluate, overlay, quote
from test_indicator_dashboard import history_baseline, full_day_history_baseline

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



class TestRollingQuoteVolume(unittest.TestCase):
    def rolling(self, points, cutoff, **kwargs):
        return evaluate_counter(points, cutoff=cutoff, **kwargs).rolling

    def test_late_admission_exact_window_without_opening_reference(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a, 1000), sample(b, 1250)), b)
        self.assertEqual(result.volume.value, 250)
        self.assertEqual(result.volume.status, "ready")
        self.assertEqual(result.actual_seconds, 60)
        self.assertEqual(result.start_lag_seconds, 0)
        self.assertEqual(result.reference.received_at_utc, a)

    def test_insufficient_full_window_expands_from_first_observation(self):
        a = at(10, 13)
        result = self.rolling((sample(a, 1000), sample(a+timedelta(seconds=30), 1250)), a+timedelta(seconds=30))
        self.assertEqual(result.volume.status, "partial")
        self.assertEqual(result.volume.value, 250)
        self.assertEqual(result.window_mode, "first_observation_expanding")
        self.assertEqual(result.actual_seconds, 30)
        self.assertEqual(result.start_lag_seconds, -30)
        self.assertIn("earlier volume is unknown", result.volume.reason)

    def test_reference_before_boundary_with_actual_span(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a-timedelta(seconds=3), 1000), sample(a+timedelta(seconds=1), 1100), sample(b, 1250)), b)
        self.assertEqual(result.volume.value, 250)
        self.assertEqual(result.actual_seconds, 63)
        self.assertEqual(result.start_lag_seconds, 3)

    def test_excessive_start_lag_withholds_value(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a-timedelta(seconds=6), 1000), sample(b, 1250)), b)
        self.assertEqual(result.volume.status, "unavailable")
        self.assertIsNone(result.volume.value)
        self.assertEqual(result.start_lag_seconds, 6)

    def test_stale_and_failed_latest_are_partial(self):
        a, b = at(10, 13), at(10, 14)
        points = (sample(a, 1000), sample(b, 1250))
        stale = self.rolling(points, b+timedelta(seconds=6))
        self.assertEqual(stale.volume.status, "partial")
        self.assertEqual(stale.volume.value, 250)
        failed = self.rolling(points+(sample(b+timedelta(seconds=1), None, received=False, status="timeout"),), b+timedelta(seconds=1))
        self.assertEqual(failed.volume.status, "partial")
        self.assertEqual(failed.volume.value, 250)

    def test_reset_inside_window_withholds_even_after_recovery(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a, 1000), sample(a+timedelta(seconds=20), 900), sample(b, 1250)), b)
        self.assertEqual(result.volume.status, "unavailable")
        self.assertIsNone(result.volume.value)

    def test_old_reset_does_not_poison_rolling_window(self):
        a, b = at(10, 13), at(10, 14)
        result = evaluate_counter((sample(a-timedelta(seconds=30), 5000), sample(a, 1000), sample(b, 1250)), cutoff=b)
        self.assertIsNone(result.volume.value)
        self.assertEqual(result.rolling.volume.value, 250)
        self.assertEqual(result.rolling.volume.status, "ready")

    def test_conflict_at_reference_receipt_is_included(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a, 1000, identity="a"), sample(a, 1001, identity="b"), sample(b, 1250)), b)
        self.assertEqual(result.volume.status, "unavailable")

    def test_valid_zero_and_unchanged_provider_timestamp(self):
        a, b = at(10, 13), at(10, 14)
        result = self.rolling((sample(a, 1000), sample(b, 1000, provider=a)), b)
        self.assertEqual(result.volume.value, 0)
        self.assertEqual(result.volume.status, "ready")

    def test_replay_causality_and_configurable_interval(self):
        a, b = at(10, 13), at(10, 14)
        mid = a+timedelta(seconds=30)
        points = (sample(a, 1000), sample(mid, 1100), sample(b, 1250, available=b+timedelta(seconds=2)))
        before = self.rolling(points, b, rolling_seconds=30)
        after = self.rolling(points, b+timedelta(seconds=2), rolling_seconds=30)
        self.assertEqual(before.volume.value, 100)
        self.assertEqual(after.volume.value, 150)
        self.assertEqual(self.rolling(points, b, rolling_seconds=30), before)
        self.assertEqual(self.rolling(points, b+timedelta(seconds=2)).volume.value, 250)


    def test_opening_expansion_and_transition_to_full_window(self):
        first = opening_sample()
        t30 = OPEN+timedelta(seconds=30)
        t60 = OPEN+timedelta(seconds=60)
        t61 = OPEN+timedelta(seconds=61)
        points = (first, sample(t30, 1400), sample(t60, 1800), sample(t61, 1850))
        early = self.rolling(points, t30)
        self.assertEqual(early.volume.value, 400)
        self.assertEqual(early.volume.status, "ready")
        self.assertEqual(early.window_mode, "opening_provisional")
        self.assertEqual(early.target_start_utc, OPEN)
        self.assertAlmostEqual(early.actual_seconds, 29.45)
        self.assertAlmostEqual(early.start_lag_seconds, -.55)
        self.assertIn("provisional opening", early.volume.reason)
        self.assertEqual(self.rolling(points, t60).window_mode, "opening_provisional")
        full = self.rolling(points, t61)
        self.assertEqual(full.window_mode, "rolling")
        self.assertEqual(full.volume.value, 850)
        self.assertAlmostEqual(full.actual_seconds, 60.45)
        self.assertEqual(full.volume.definition_version, 2)

    def test_opening_posttrade_first_receipt_is_partial(self):
        a = OPEN+timedelta(seconds=1)
        b = OPEN+timedelta(seconds=30)
        result = self.rolling((sample(a, 1500), sample(b, 1850)), b)
        self.assertEqual(result.window_mode, "first_observation_expanding")
        self.assertEqual(result.volume.status, "partial")
        self.assertEqual(result.volume.value, 350)
        self.assertEqual(result.actual_seconds, 29)
        self.assertEqual(result.target_start_utc, OPEN)

    def test_single_receipt_and_equal_time_duplicates_wait(self):
        a = OPEN+timedelta(seconds=1)
        for points in ((sample(a, 1000),),
                       (sample(a, 1000, identity="a"), sample(a, 1000, identity="b"))):
            result = self.rolling(points, a)
            self.assertEqual(result.volume.status, "waiting")
            self.assertIsNone(result.volume.value)
            self.assertEqual(result.actual_seconds, 0)

    def test_conflicting_equal_receipts_withhold_expanding_result(self):
        a = OPEN+timedelta(seconds=1)
        result = self.rolling((sample(a, 1000, identity="a"), sample(a, 1100, identity="b")), a)
        self.assertEqual(result.volume.status, "unavailable")
        self.assertIsNone(result.volume.value)

    def test_expansion_does_not_substitute_preopen_quote(self):
        b = OPEN+timedelta(seconds=30)
        points = (sample(OPEN-timedelta(minutes=5), 500), opening_sample(), sample(b, 1400))
        result = self.rolling(points, b)
        self.assertEqual(result.volume.value, 400)
        self.assertEqual(result.reference.value, 1000)
        self.assertEqual(result.window_mode, "opening_provisional")
        before = self.rolling(points, OPEN-timedelta(seconds=1))
        self.assertEqual(before.volume.status, "waiting")
        self.assertIsNone(before.volume.value)

    def test_opening_expansion_does_not_use_unavailable_receipt(self):
        a = opening_sample()
        b = OPEN+timedelta(seconds=30)
        points = (a, sample(b, 1400, available=b+timedelta(seconds=2)))
        before = self.rolling(points, b)
        self.assertEqual(before.volume.status, "waiting")
        self.assertIsNone(before.volume.value)
        later = self.rolling(points, b+timedelta(seconds=2))
        self.assertEqual(later.volume.value, 400)
        self.assertEqual(self.rolling(points, b), before)

    def test_promotion_reuses_previous_channel_observations(self):
        a, b = at(10, 13), at(10, 14)
        points = (replace(sample(a, 1000), channel="uni"),
                  replace(sample(a+timedelta(seconds=30), 1300), channel="focus"),
                  sample(b, 1600))
        early = self.rolling(points, a+timedelta(seconds=30))
        self.assertEqual(early.volume.value, 300)
        self.assertEqual(early.reference.channel, "uni")
        self.assertEqual(early.window_mode, "first_observation_expanding")
        full = self.rolling(points, b)
        self.assertEqual(full.volume.value, 600)
        self.assertEqual(full.reference.channel, "uni")
        self.assertEqual(full.window_mode, "rolling")

    def test_expanding_counter_decrease_remains_unavailable(self):
        a = OPEN+timedelta(seconds=1)
        b = OPEN+timedelta(seconds=20)
        result = self.rolling((sample(a, 1000), sample(b, 900)), b)
        self.assertEqual(result.window_mode, "first_observation_expanding")
        self.assertEqual(result.volume.status, "unavailable")
        self.assertIsNone(result.volume.value)

    def test_opening_stale_expansion_partial_and_zero_valid(self):
        b = OPEN+timedelta(seconds=30)
        points = (opening_sample(), sample(b, 1000))
        result = self.rolling(points, b)
        self.assertEqual(result.volume.value, 0)
        self.assertEqual(result.volume.status, "ready")
        stale = self.rolling(points, b+timedelta(seconds=6))
        self.assertEqual(stale.volume.value, 0)
        self.assertEqual(stale.volume.status, "partial")

    def test_invalid_window_parameter_is_rejected(self):
        with self.assertRaises(ValueError):
            self.rolling((sample(at(10, 13), 1000),), at(10, 13), rolling_seconds=True)


class TestRollingDailyCandleRatio(unittest.TestCase):
    def snapshot(self, *, baseline=None, cutoff=None, latest=1250, **kwargs):
        a, b = at(10, 13), at(10, 14)
        data = overlay(quotes=(sample(a, 1000), sample(b, latest)), cutoff=cutoff or b)
        data = replace(data, cache=None, candles=())
        kwargs.setdefault("session_close", at(16, 0))
        return evaluate(data, baseline=baseline, **kwargs)


    def test_opening_normalization_before_full_window(self):
        b = OPEN+timedelta(seconds=30)
        data = overlay(quotes=(opening_sample(), sample(b, 1400)), cutoff=b)
        result = evaluate(data, session_close=at(16, 0), baseline=full_day_history_baseline("TEST"))
        self.assertEqual(result.quote_counter.rolling.window_mode, "opening_provisional")
        self.assertAlmostEqual(result.rolling_daily_ratio.value, .04)
        self.assertEqual(result.rolling_daily_ratio.status, "ready")
        self.assertEqual(result.rolling_daily_ratio.definition_version, 2)

    def test_first_observation_expansion_normalization_is_partial(self):
        a, b = at(10, 13), at(10, 13, 30)
        data = overlay(quotes=(sample(a, 1000), sample(b, 1250)), cutoff=b)
        result = evaluate(data, session_close=at(16, 0), baseline=full_day_history_baseline("TEST"))
        self.assertAlmostEqual(result.rolling_daily_ratio.value, .025)
        self.assertEqual(result.rolling_daily_ratio.status, "partial")
        self.assertEqual(result.quote_counter.rolling.actual_seconds, 30)

    def test_full_day_reference_independent_of_current_candles(self):
        result = self.snapshot(baseline=full_day_history_baseline("TEST"))
        self.assertEqual(result.quote_counter.rolling.volume.value, 250)
        self.assertAlmostEqual(result.rolling_daily_ratio.value, 0.025)
        self.assertEqual(result.rolling_daily_ratio.unit, "fraction")
        self.assertEqual(result.rolling_daily_ratio.status, "ready")
        self.assertEqual(result.rolling_daily_point.through_minute, 960)
        self.assertIn("mixed-basis", result.rolling_daily_ratio.reason)
        self.assertIsNone(result.volume.value)
        self.assertIsNone(result.relative_volume.value)

    def test_missing_history_does_not_hide_raw_rolling(self):
        result = self.snapshot()
        self.assertEqual(result.quote_counter.rolling.volume.value, 250)
        self.assertIsNone(result.rolling_daily_ratio.value)
        self.assertEqual(result.rolling_daily_ratio.status, "waiting")

    def test_zero_daily_median_is_undefined(self):
        result = self.snapshot(baseline=full_day_history_baseline("TEST", daily_median=0))
        self.assertEqual(result.quote_counter.rolling.volume.value, 250)
        self.assertIsNone(result.rolling_daily_ratio.value)
        self.assertIn("zero is undefined", result.rolling_daily_ratio.reason)

    def test_zero_numerator_is_valid(self):
        result = self.snapshot(baseline=full_day_history_baseline("TEST"), latest=1000)
        self.assertEqual(result.rolling_daily_ratio.value, 0)

    def test_incomplete_historical_coverage_withholds_ratio(self):
        baseline = full_day_history_baseline("TEST")
        point = replace(baseline.points[-1], contributing_sessions=29, median_volume=None,
                        missing_sessions=(baseline.target_session,))
        result = self.snapshot(baseline=replace(baseline, points=baseline.points[:-1]+(point,)))
        self.assertIsNone(result.rolling_daily_ratio.value)
        self.assertIn("29 of 30", result.rolling_daily_ratio.reason)

    def test_shortened_target_does_not_use_truncated_daily_median(self):
        result = self.snapshot(baseline=history_baseline("TEST"), session_close=at(13, 0))
        self.assertEqual(result.quote_counter.rolling.volume.value, 250)
        self.assertIsNone(result.rolling_daily_ratio.value)
        self.assertIsNone(result.rolling_daily_point)
        self.assertIn("shortened target", result.rolling_daily_ratio.reason)

    def test_wrong_symbol_reference_not_used(self):
        result = self.snapshot(baseline=full_day_history_baseline("OTHER"))
        self.assertIsNone(result.rolling_daily_ratio.value)
        self.assertIsNone(result.rolling_daily_point)

    def test_future_preparation_not_visible_in_live_mode(self):
        baseline = replace(full_day_history_baseline("TEST"), prepared_at_utc=at(10, 15))
        result = self.snapshot(baseline=baseline, live_mode=True)
        self.assertEqual(result.rolling_daily_ratio.status, "waiting")
        self.assertIsNone(result.rolling_daily_ratio.value)

    def test_stale_raw_window_retains_partial_quality(self):
        result = self.snapshot(baseline=full_day_history_baseline("TEST"), cutoff=at(10, 14, 6))
        self.assertAlmostEqual(result.rolling_daily_ratio.value, 0.025)
        self.assertEqual(result.rolling_daily_ratio.status, "partial")


if __name__ == "__main__":
    unittest.main()
