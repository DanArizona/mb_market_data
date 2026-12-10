"""Compiled time-of-day history versus independent selected-symbol calculations."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_candle_volume import CumulativeCandleVolume
from mb_market_data.indicator_history_reference import CumulativeCandleReference
from test_indicator_dashboard import history_baseline, full_day_history_baseline
from test_volume_indicators import at, bar, evaluate, overlay


class TestCumulativeCandleReference(unittest.TestCase):
    def compile(self, source, baseline, *, closing=None, error=None):
        closing = closing or at(13, 0)
        volume = CumulativeCandleVolume.from_cache(
            symbol=source.symbol, session_date=source.session_date,
            session_open=at(9, 30), session_close=closing, cache=source.cache,
        )
        reference = CumulativeCandleReference.from_baseline(
            symbol=source.symbol, session_date=source.session_date,
            session_open=at(9, 30), session_close=closing, baseline=baseline,
            baseline_error=error, cache_provider=source.cache.provider if source.cache else None,
        )
        return volume, reference

    def parity(self, source, baseline, cutoff, *, compiled=None, closing=None,
               error=None, live_mode=False):
        closing = closing or at(13, 0)
        volume, reference = compiled or self.compile(source, baseline, closing=closing, error=error)
        current = volume.evaluate(at=cutoff, live_mode=live_mode)
        actual, point = reference.normalize(current.regular, live_mode=live_mode, cutoff=cutoff)
        expected = evaluate(
            replace(source, replay_time_utc=cutoff), session_close=closing,
            baseline=baseline, baseline_error=error, live_mode=live_mode,
        )
        self.assertEqual(current.regular, expected.volume)
        self.assertEqual(actual, expected.relative_volume)
        self.assertEqual(point, expected.baseline_point)
        return actual, point

    def test_all_boundaries_normal_and_shortened_session(self):
        for closing, baseline, count in (
            (at(13, 0), history_baseline("TEST"), 42),
            (at(16, 0), full_day_history_baseline("TEST"), 78),
        ):
            source = overlay([bar(9, 30, 100), bar(10, 0, 150)],
                             requested_until=closing)
            compiled = self.compile(source, baseline, closing=closing)
            self.assertEqual(len(compiled[1].points), count + 1)
            self.assertIsNone(compiled[1].point_at(at(9, 30)))
            self.assertIsNone(compiled[1].point_at(at(9, 35, 1)))
            for index in range(count + 1):
                cutoff = at(9, 30) + index * timedelta(minutes=5)
                with self.subTest(close=closing, cutoff=cutoff):
                    result, point = self.parity(source, baseline, cutoff,
                                                closing=closing, compiled=compiled)
                    if index:
                        self.assertIs(point, baseline.points[index - 1])
                        self.assertIsNotNone(result.value)

    def test_partial_and_zero_medians_are_not_filled(self):
        source = overlay([bar(9, 30, 100), bar(9, 35, 200)])
        for baseline in (
            history_baseline("TEST", missing_second=True),
            history_baseline("TEST", second=0),
            replace(history_baseline("TEST"), points=history_baseline("TEST").points[:1]),
        ):
            compiled = self.compile(source, baseline)
            self.assertEqual(self.parity(source, baseline, at(9, 35), compiled=compiled)[0].value, 2)
            result, _ = self.parity(source, baseline, at(9, 40), compiled=compiled)
            self.assertEqual(result.status, "unavailable")
            self.assertIsNone(result.value)

    def test_missing_and_incompatible_reference(self):
        source = overlay()
        baseline = history_baseline("TEST")
        for requested, error in (
            (None, None),
            (None, "catalog unavailable"),
            (replace(baseline, symbol="OTHER"), None),
            (replace(baseline, definition_version=1), None),
            (replace(baseline, volume_basis="other"), None),
            (replace(baseline, target_close_utc=at(16, 0)), None),
        ):
            with self.subTest(baseline=requested, error=error):
                result, point = self.parity(source, requested, at(9, 35), error=error)
                self.assertIsNone(result.value)
                self.assertIsNone(point)

    def test_live_preparation_gate_and_historical_policy(self):
        source = overlay(received=at(9, 35))
        baseline = replace(history_baseline("TEST"), prepared_at_utc=at(9, 36))
        compiled = self.compile(source, baseline)
        early, point = self.parity(source, baseline, at(9, 35, 5), live_mode=True, compiled=compiled)
        self.assertEqual(early.status, "waiting")
        self.assertIsNone(point)
        self.assertEqual(self.parity(source, baseline, at(9, 36), live_mode=True, compiled=compiled)[0].value, 2)
        self.assertEqual(self.parity(source, baseline, at(9, 35), compiled=compiled)[0].value, 2)

    def test_stale_numerator_uses_earlier_supported_boundary(self):
        source = overlay([bar(9, 30, 100)], requested_until=at(9, 35))
        baseline = history_baseline("TEST")
        result, point = self.parity(source, baseline, at(9, 50))
        self.assertEqual((result.value, result.status), (2, "partial"))
        self.assertEqual(point.through_minute, 575)
        missing = replace(source, cache=None, candles=())
        result, point = self.parity(missing, baseline, at(9, 50))
        self.assertEqual(result.status, "waiting")
        self.assertIsNone(point)

    def test_replacement_provenance_and_future_numerator_guard(self):
        source = overlay()
        first = history_baseline("TEST")
        second = replace(history_baseline("TEST", first=200), source_fingerprint="e"*64)
        before = self.compile(source, first)
        after = self.compile(source, second)
        self.assertEqual(self.parity(source, first, at(9, 35), compiled=before)[0].value, 2)
        self.assertEqual(self.parity(source, second, at(9, 35), compiled=after)[0].value, .5)
        self.assertEqual(before[1].baseline.source_fingerprint, first.source_fingerprint)
        self.assertEqual(after[1].baseline.source_fingerprint, second.source_fingerprint)
        self.assertEqual(self.parity(source, first, at(9, 35), compiled=before)[0].value, 2)
        current = before[0].evaluate(at=at(9, 35))
        with self.assertRaises(ValueError):
            before[1].normalize(current.regular, live_mode=False, cutoff=at(9, 34))


if __name__ == "__main__":
    unittest.main()
