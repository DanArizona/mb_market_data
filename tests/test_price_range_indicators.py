"""Pure price range calculations and causal quote adapter tests."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_core import (
    INDICATOR_DEFINITIONS, SESSION_PRICE_RANGE, SESSION_POSITIVE_RANGE,
    SESSION_NEGATIVE_RANGE, calculate_price_ranges,
)
from test_volume_indicators import at, evaluate, overlay, quote

OPEN = at(9, 30)
CLOSE = at(13, 0)


def sample(when, prices=(10, 13, 8), *, channel="hot", available=None, scheduled=None,
           regular=None, received=True, realtime=1, status="quote", seconds=None, identity=None):
    point = quote(when.hour, when.minute, second=when.second, identifier=identity or when.isoformat(), status=status)
    return replace(
        point, available_at_utc=available or when, scheduled_at_utc=scheduled or when,
        response_received_at_utc=when if received else None,
        channel=channel, poll_seconds=seconds,
        values={
            "realtime": realtime, "quote_open_price": prices[0], "quote_high_price": prices[1],
            "quote_low_price": prices[2], "quote_time_ms": int(when.timestamp()*1000),
            "regular_market_trade_time_ms": int((regular or when).timestamp()*1000),
        },
    )


def snapshot(points, cutoff, **kwargs):
    data = replace(overlay(quotes=points, cutoff=cutoff), cache=None, candles=())
    return evaluate(data, **kwargs).price_ranges


class TestPriceRangeMath(unittest.TestCase):
    def test_formula_and_registered_dependencies(self):
        total, p, n = calculate_price_ranges(10, 13, 8, through_utc=at(10, 0))
        self.assertEqual((total.value, p.value, n.value), (50, 30, 20))
        self.assertEqual(total.value, p.value+n.value)
        self.assertEqual(total.dependencies, (SESSION_POSITIVE_RANGE.definition_id, SESSION_NEGATIVE_RANGE.definition_id))
        self.assertIs(INDICATOR_DEFINITIONS[total.definition_id], SESSION_PRICE_RANGE)
        self.assertEqual((total.unit, p.unit, n.unit), ("percent", "percent", "percent"))
        self.assertEqual(total.definition_version, 1)

    def test_equal_prices_and_ranges_above_one_hundred(self):
        self.assertEqual(tuple(r.value for r in calculate_price_ranges(10, 10, 10, through_utc=OPEN)), (0, 0, 0))
        total, p, n = calculate_price_ranges(10, 35, 5, through_utc=OPEN)
        self.assertEqual((total.value, p.value, n.value), (300, 250, 50))

    def test_bad_prices_never_fabricate_or_clamp_result(self):
        for prices in ((0, 13, 8), (None, 13, 8), (True, 13, 8), (10, float("inf"), 8),
                       (10, 13, float("nan")), (10, 9, 8), (10, 13, 11), (10, 13, -1),
                       ("10", 13, 8), (1e-300, 1e300, 1e-300)):
            with self.subTest(prices=prices):
                result = calculate_price_ranges(*prices, through_utc=OPEN)
                self.assertTrue(all(r.value is None and r.status=="unavailable" for r in result))

    def test_quality_propagates_to_dependents(self):
        result = calculate_price_ranges(10, 13, 8, through_utc=OPEN, status="partial", reason="test")
        self.assertEqual(tuple(r.value for r in result), (50, 30, 20))
        self.assertTrue(all(r.status=="partial" and r.reason=="test" for r in result))
        waiting = calculate_price_ranges(None, None, None, through_utc=None, status="waiting")
        self.assertTrue(all(r.status=="waiting" and r.value is None for r in waiting))


class TestQuotePriceRangeSnapshot(unittest.TestCase):
    def test_late_first_quote_supplies_all_three_without_history(self):
        t = at(11, 15)
        r = snapshot((sample(t),), t)
        self.assertEqual((r.range.value, r.p_range.value, r.n_range.value), (50, 30, 20))
        self.assertEqual(r.range.status, "ready")
        self.assertEqual(r.reference.received_at_utc, t)
        self.assertIn("not independently verified", r.range.reason)

    def test_preopen_and_prior_session_trade_cannot_supply_current_open(self):
        points = (sample(OPEN-timedelta(seconds=1)), sample(OPEN+timedelta(seconds=1), regular=OPEN-timedelta(days=1)))
        early = snapshot(points, OPEN-timedelta(seconds=1))
        self.assertEqual(early.range.status, "waiting")
        later = snapshot(points, OPEN+timedelta(seconds=1))
        self.assertEqual(later.range.status, "waiting")
        self.assertIn("same-session", later.range.reason)
        self.assertIsNone(later.range.value)

    def test_no_future_acquisition_and_deterministic_backward_seek(self):
        a, b = at(10, 0), at(10, 0, 2)
        points = (sample(a, (10, 11, 9)), sample(b, available=b+timedelta(seconds=1)))
        earlier = snapshot(points, b)
        self.assertEqual(earlier.range.value, 20)
        after = snapshot(points, b+timedelta(seconds=1))
        self.assertEqual(after.range.value, 50)
        self.assertEqual(snapshot(points, b), earlier)

    def test_missing_newer_triplet_preserves_one_coherent_reference_as_partial(self):
        a, b = at(10, 0), at(10, 0, 2)
        r = snapshot((sample(a), sample(b, (12, None, 6))), b)
        self.assertEqual(r.range.value, 50)
        self.assertEqual(r.range.status, "partial")
        self.assertEqual((r.reference.open_price, r.reference.high_price, r.reference.low_price), (10, 13, 8))
        self.assertIn("last coherent", r.range.reason)

    def test_failed_acquisition_marks_previous_reference_partial(self):
        a, b = at(10, 0), at(10, 0, 2)
        r = snapshot((sample(a), sample(b, status="request_error", received=False)), b)
        self.assertEqual(r.range.value, 50)
        self.assertEqual(r.range.status, "partial")
        self.assertEqual(r.reference.received_at_utc, a)

    def test_missing_delayed_and_inconsistent_prices_do_not_produce_ranges(self):
        t = at(10, 0)
        for point in (sample(t, (None, 13, 8)), sample(t, realtime=0),
                      sample(t, (10, 8, 9)), sample(t, received=False)):
            with self.subTest(values=point.values):
                r = snapshot((point,), t)
                self.assertIsNone(r.reference)
                self.assertIsNone(r.range.value)
                self.assertEqual(r.range.status, "unavailable")

    def test_new_coherent_quote_may_narrow_range_no_high_water_clamp(self):
        a, b = at(10, 0), at(10, 0, 2)
        r = snapshot((sample(a), sample(b, (10, 12, 9))), b)
        self.assertEqual((r.range.value, r.p_range.value, r.n_range.value), (30, 20, 10))

    def test_receipt_order_not_insertion_or_acquisition_completion_order(self):
        a, b = at(10, 0), at(10, 0, 2)
        points = (sample(b, (10, 13, 8), channel="hot"),
                  sample(a, (10, 11, 9), channel="uni", available=b+timedelta(seconds=1)))
        r = snapshot(points, b+timedelta(seconds=1))
        self.assertEqual(r.range.value, 50)
        self.assertEqual(r.reference.channel, "hot")

    def test_short_session_excludes_after_close_and_uses_last_receipt(self):
        a, b = CLOSE-timedelta(seconds=2), CLOSE+timedelta(seconds=1)
        r = snapshot((sample(a), sample(b, (10, 30, 1))), b)
        self.assertEqual(r.range.value, 50)
        self.assertEqual(r.reference.received_at_utc, a)
        self.assertEqual(r.age_seconds, 2)

    def test_freshness_respects_recorded_slot_spacing(self):
        t = at(10, 0)
        uni = sample(t, channel="uni", seconds=(0, 30))
        self.assertEqual(snapshot((uni,), t+timedelta(seconds=35)).range.status, "ready")
        stale = snapshot((uni,), t+timedelta(seconds=36))
        self.assertEqual(stale.range.status, "partial")
        self.assertEqual(stale.reference.freshness_seconds, 35)
        focus = sample(t, channel="focus", seconds=(10, 20, 40, 50))
        self.assertEqual(snapshot((focus,), t+timedelta(seconds=25)).range.status, "ready")
        hot = sample(t, channel="hot", seconds=(2, 4, 6, 8))
        self.assertEqual(snapshot((hot,), t).reference.freshness_seconds, 59)

    def test_missing_bounds_and_wrong_evaluation_day(self):
        t = at(10, 0)
        r = snapshot((sample(t),), t, session_close=None)
        self.assertEqual(r.range.status, "unavailable")
        r = snapshot((sample(t),), t+timedelta(days=1))
        self.assertEqual(r.range.status, "unavailable")

    def test_live_evaluation_receipt_gate(self):
        a, b = at(10, 0), at(10, 0, 2)
        points = (sample(a, (10, 11, 9)), sample(b, available=b+timedelta(seconds=1)))
        before = snapshot(points, a, live_mode=True, evaluation_time_utc=b)
        self.assertEqual(before.range.value, 20)
        after = snapshot(points, a, live_mode=True, evaluation_time_utc=b+timedelta(seconds=1))
        self.assertEqual(after.range.value, 50)


if __name__ == "__main__":
    unittest.main()
