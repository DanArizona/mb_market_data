"""Same-boundary composition and quality rules for historical relative volume."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_core import (
    calculate_regular_session_volume, calculate_relative_regular_session_volume,
)
from test_indicator_dashboard import history_baseline
from test_volume_indicators import at, bar, evaluate, overlay


def reference(**changes):
    return replace(history_baseline("TEST"), **changes)


class TestRelativeVolumeCore(unittest.TestCase):
    def test_ratio_is_a_multiple_with_an_explicit_volume_dependency(self):
        volume = calculate_regular_session_volume(350, 50, through_utc=at(9, 40))
        result = calculate_relative_regular_session_volume(
            volume, 200, baseline_through_utc=at(9, 40),
        )
        self.assertEqual((result.value, result.unit, result.status), (1.5, "multiple", "ready"))
        self.assertEqual(result.dependencies, (volume.definition_id,))

    def test_actual_zero_numerator_is_valid_but_zero_median_is_undefined(self):
        volume = calculate_regular_session_volume(0, 0, through_utc=at(9, 35))
        self.assertEqual(calculate_relative_regular_session_volume(
            volume, 100, baseline_through_utc=at(9, 35),
        ).value, 0)
        undefined = calculate_relative_regular_session_volume(
            volume, 0, baseline_through_utc=at(9, 35),
        )
        self.assertIsNone(undefined.value)
        self.assertIn("undefined", undefined.reason)

    def test_incompatible_dependency_and_boundary_are_rejected(self):
        volume = calculate_regular_session_volume(100, 0, through_utc=at(9, 35))
        with self.assertRaises(ValueError):
            calculate_relative_regular_session_volume(
                replace(volume, definition_version=1), 100,
                baseline_through_utc=at(9, 35),
            )
        mismatch = calculate_relative_regular_session_volume(
            volume, 100, baseline_through_utc=at(9, 40),
        )
        self.assertIsNone(mismatch.value)
        self.assertIn("same time boundary", mismatch.reason)

    def test_invalid_history_is_not_treated_as_zero_or_a_numeric_ratio(self):
        volume = calculate_regular_session_volume(100, 0, through_utc=at(9, 35))
        for median in (None, True, -1, float("nan"), float("inf"), "100"):
            with self.subTest(median=median):
                result = calculate_relative_regular_session_volume(
                    volume, median, baseline_through_utc=at(9, 35),
                )
                self.assertEqual(result.status, "unavailable")
                self.assertIsNone(result.value)


class TestRelativeVolumeAdapter(unittest.TestCase):
    def test_sparse_internal_interval_allows_ratio_but_tail_limits_boundary(self):
        gapped = evaluate(
            overlay([bar(9, 35, 100)], cutoff=at(9, 40)), baseline=reference(),
        )
        self.assertEqual(gapped.volume.value, 100)
        self.assertEqual(gapped.relative_volume.value, 0.5)
        self.assertEqual(gapped.relative_volume.status, "ready")
        self.assertIn("no reported volume", gapped.relative_volume.reason)
        tail = evaluate(
            overlay([bar(9, 30, 100)], cutoff=at(9, 45)), baseline=reference(),
        )
        self.assertEqual((tail.relative_volume.value, tail.relative_volume.status), (2, "partial"))
        self.assertEqual(tail.relative_volume.through_utc, tail.volume.through_utc)
        self.assertEqual(tail.baseline_point.through_minute, 575)

    def test_identity_schedule_and_basis_must_match(self):
        cases = (
            {"symbol": "OTHER"},
            {"target_session": reference().target_session - timedelta(days=1)},
            {"lookback_sessions": 29}, {"definition_version": 1},
            {"provider": "Another provider"}, {"volume_basis": "daily_total"},
            {"target_close_utc": at(16, 0)},
        )
        for values in cases:
            with self.subTest(values=values):
                result = evaluate(baseline=reference(**values))
                self.assertEqual(result.volume.value, 100)
                self.assertIsNone(result.relative_volume.value)
                self.assertIsNone(result.baseline)
                self.assertIsNone(result.baseline_point)

    def test_live_preparation_cannot_arrive_from_the_future(self):
        source = overlay(received=at(9, 35))
        future = reference(prepared_at_utc=at(9, 36))
        live = evaluate(source, baseline=future, live_mode=True,
                        evaluation_time_utc=at(9, 35, 5))
        self.assertEqual(live.relative_volume.status, "waiting")
        self.assertIsNone(live.relative_volume.value)
        historical = evaluate(source, baseline=future)
        self.assertEqual(historical.relative_volume.value, 2)
        self.assertEqual(historical.availability_policy, "modeled_bar_completion")

    def test_partial_historical_curve_can_support_an_earlier_complete_point(self):
        baseline = history_baseline("TEST", missing_second=True)
        first = evaluate(baseline=baseline)
        self.assertEqual((first.relative_volume.value, first.relative_volume.status), (2, "ready"))
        second = evaluate(
            overlay([bar(9, 30, 100), bar(9, 35, 200)], cutoff=at(9, 40)),
            baseline=baseline,
        )
        self.assertEqual(second.volume.status, "ready")
        self.assertIsNone(second.relative_volume.value)
        self.assertIn("29 of 30", second.relative_volume.reason)

    def test_missing_history_and_missing_current_data_have_distinct_reasons(self):
        missing_history = evaluate()
        self.assertEqual(missing_history.volume.value, 100)
        self.assertEqual(missing_history.relative_volume.status, "waiting")
        self.assertIn("not been prepared", missing_history.relative_volume.reason)
        source = replace(overlay(), cache=None)
        missing_current = evaluate(source, baseline=reference())
        self.assertIsNone(missing_current.relative_volume.value)
        self.assertIn("five-minute bar dataset", missing_current.relative_volume.reason)


if __name__ == "__main__":
    unittest.main()
