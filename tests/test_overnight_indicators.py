"""Overnight share turnover: sparse returned candles and causal coverage."""
from dataclasses import replace
import unittest

from mb_market_data.indicator_core import (
    OVERNIGHT_REPORTED_VOLUME, OVERNIGHT_SHARE_TURNOVER,
    calculate_overnight_reported_volume, calculate_overnight_share_turnover,
    calculate_regular_session_volume,
)
from test_volume_indicators import at, bar, evaluate, overlay, quote


class TestOvernightIndicators(unittest.TestCase):
    def test_single_premarket_candle_full_request(self):
        result = evaluate(overlay([bar(8, 45, 12000)], cutoff=at(9, 30),
                                  requested_until=at(9, 30), quotes=(quote(9, 30, 200000),)))
        ov = result.overnight
        self.assertEqual((ov.volume.value, ov.turnover.value), (12000, 6))
        self.assertEqual(ov.volume.status, "ready")
        self.assertEqual(ov.turnover.status, "ready")
        self.assertEqual((ov.expected_intervals, ov.supported_intervals, ov.returned_intervals, ov.omitted_intervals),
                         (114, 114, 1, 113))
        self.assertIsNone(result.volume.value)

    def test_midnight_and_last_preopen_bar_included_regular_excluded(self):
        bars = [bar(0, 0, 10), bar(0, 55, 20), bar(9, 25, 30), bar(9, 30, 1000), bar(13, 0, 999)]
        result = evaluate(overlay(bars, cutoff=at(13, 10)))
        self.assertEqual(result.overnight.volume.value, 60)
        self.assertEqual(result.overnight.turnover.value, 6)
        self.assertEqual(result.volume.value, 1000)
        self.assertEqual(result.overnight.volume.through_utc, at(9, 30))

    def test_no_preopen_bars_uses_only_visible_regular_evidence(self):
        source = overlay([bar(9, 30, 100)], cutoff=at(9, 30))
        early = evaluate(source).overnight
        self.assertIsNone(early.volume.value)
        self.assertEqual(early.volume.status, "waiting")
        later = evaluate(replace(source, replay_time_utc=at(9, 35))).overnight
        self.assertEqual((later.volume.value, later.turnover.value), (0, 0))
        self.assertEqual(later.volume.status, "ready")
        self.assertTrue(later.zero_from_regular_evidence)
        self.assertEqual(later.omitted_intervals, 114)
        self.assertEqual(evaluate(source).overnight, early)

    def test_empty_dataset_is_not_zero(self):
        ov = evaluate(overlay([], requested_until=at(9, 40), cutoff=at(9, 40))).overnight
        self.assertIsNone(ov.volume.value)
        self.assertIsNone(ov.turnover.value)
        self.assertIsNone(ov.omitted_intervals)
        self.assertEqual(ov.volume.status, "waiting")

    def test_partial_premarket_and_final_transition(self):
        source = overlay([bar(9, 0, 20), bar(9, 25, 30)], cutoff=at(9, 27),
                         requested_until=at(9, 30), quotes=(quote(9, 5, 1000),))
        before = evaluate(source).overnight
        self.assertEqual((before.volume.value, before.turnover.value), (20, 2))
        self.assertEqual(before.volume.status, "partial")
        self.assertEqual(before.supported_through_utc, at(9, 25))
        after = evaluate(replace(source, replay_time_utc=at(9, 30))).overnight
        self.assertEqual((after.volume.value, after.turnover.value), (50, 5))
        self.assertEqual(after.volume.status, "ready")

    def test_unacquired_trailing_interval_stays_partial_after_open(self):
        ov = evaluate(overlay([bar(9, 0, 80)], cutoff=at(9, 45),
                              requested_until=at(9, 20))).overnight
        self.assertEqual(ov.volume.value, 80)
        self.assertEqual(ov.volume.status, "partial")
        self.assertEqual(ov.supported_through_utc, at(9, 20))
        self.assertEqual(ov.supported_intervals, 112)

    def test_missing_midnight_prefix_is_unknown(self):
        ov = evaluate(overlay([bar(9, 0, 80)], requested_from=at(4, 0),
                              requested_until=at(9, 30), cutoff=at(9, 35))).overnight
        self.assertEqual(ov.volume.status, "unavailable")
        self.assertIsNone(ov.volume.value)

    def test_live_receipt_gate_and_unsupported_final_bar(self):
        source = overlay([bar(9, 0, 20), bar(9, 25, 30)], requested_until=at(9, 30),
                         received=at(9, 29, 59), cutoff=at(9, 30))
        early = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 29, 58)).overnight
        self.assertEqual(early.volume.status, "waiting")
        result = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 30)).overnight
        self.assertEqual(result.volume.value, 20)
        self.assertEqual(result.volume.status, "partial")
        self.assertEqual(result.supported_through_utc, at(9, 25))

    def test_regular_tail_does_not_invalidate_full_overnight_value(self):
        source = overlay([bar(9, 25, 400), bar(9, 30, 100)], cutoff=at(11, 0))
        result = evaluate(source)
        self.assertEqual(result.overnight.turnover.value, 40)
        self.assertEqual(result.overnight.volume.status, "ready")
        self.assertEqual(result.volume.status, "partial")
        self.assertEqual(result.overnight.volume.through_utc, at(9, 30))

    def test_missing_shares_and_later_invalid_shares_leave_raw_value(self):
        source = overlay([bar(9, 25, 100)], cutoff=at(10, 0),
                         quotes=(quote(9, 30, 1000), quote(9, 45, 0)))
        result = evaluate(source).overnight
        self.assertEqual(result.volume.value, 100)
        self.assertEqual(result.turnover.status, "unavailable")
        self.assertIsNone(result.turnover.value)
        missing = evaluate(replace(source, quote_points=())).overnight
        self.assertEqual(missing.volume.value, 100)
        self.assertIsNone(missing.turnover.value)

    def test_returned_zero_bar_is_evidence_not_missing(self):
        ov = evaluate(overlay([bar(9, 25, 0)], cutoff=at(9, 30))).overnight
        self.assertEqual(ov.volume.value, 0)
        self.assertEqual(ov.turnover.value, 0)
        self.assertFalse(ov.zero_from_regular_evidence)
        self.assertEqual(ov.returned_intervals, 1)

    def test_no_cache_or_wrong_symbol_or_schedule(self):
        source = overlay([bar(9, 25, 10)], cutoff=at(9, 30))
        self.assertEqual(evaluate(replace(source, cache=None, candles=())).overnight.volume.status, "waiting")
        self.assertIsNone(evaluate(replace(source, symbol="OTHER")).overnight.volume.value)
        self.assertEqual(evaluate(source, session_close=None).overnight.volume.status, "unavailable")

    def test_projection_integrity(self):
        source = overlay([bar(9, 25, 10)], cutoff=at(9, 30))
        for bars in ((bar(9, 25, 11),), source.candles+source.candles):
            self.assertEqual(evaluate(replace(source, candles=bars)).overnight.volume.status, "unavailable")

    def test_turnover_dependencies_quality_and_invalid_inputs(self):
        volume = calculate_overnight_reported_volume(2500, through_utc=at(9, 30),
                                                     status="ready", reason="test")
        result = calculate_overnight_share_turnover(volume, 1000)
        self.assertEqual(result.value, 250)
        self.assertEqual(result.definition_id, OVERNIGHT_SHARE_TURNOVER.definition_id)
        self.assertEqual(result.dependencies, (OVERNIGHT_REPORTED_VOLUME.definition_id,))
        for count in (True, None, -1, 1.5):
            invalid = calculate_overnight_reported_volume(count, through_utc=at(9, 30),
                                                         status="ready", reason="test")
            self.assertIsNone(invalid.value)
            self.assertEqual(invalid.status, "unavailable")
        with self.assertRaises(ValueError):
            calculate_overnight_share_turnover(
                calculate_regular_session_volume(100, 0, through_utc=at(9, 35)), 1000)


if __name__ == "__main__":
    unittest.main()
