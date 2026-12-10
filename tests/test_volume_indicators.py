"""Deterministic volume semantics and causal-boundary tests; no provider calls."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import unittest

from mb_market_data.indicator_core import (
    INDICATOR_DEFINITIONS, REGULAR_SESSION_TURNOVER, REGULAR_SESSION_VOLUME,
    calculate_regular_session_turnover, calculate_regular_session_volume,
)
from mb_market_data.observation_overlay import (
    ET, ObservationOverlayData, ObservationOverlayOHLCVCache, OverlayCandle,
    OverlayQuotePoint,
)
from mb_market_data.overlay_indicators import build_volume_indicator_snapshot

DAY = date(2026, 11, 27)
UTC = timezone.utc
MISSING = object()


def at(hour, minute, second=0, *, day=DAY):
    return datetime.combine(day, datetime.min.time(), ET).replace(
        hour=hour, minute=minute, second=second,
    )


def bar(hour, minute, volume=100, *, symbol="TEST", day=DAY):
    return OverlayCandle(symbol, at(hour, minute, day=day), 10, 11, 9, 10, volume)


def quote(hour, minute, shares=MISSING, *, second=0, identifier=None, day=DAY,
          status="quote"):
    observed = at(hour, minute, second, day=day).astimezone(UTC)
    values = {"quote_total_volume": 99_999_999, "quote_last_price": 456.0}
    if shares is not MISSING:
        values["shares_outstanding"] = shares
    return OverlayQuotePoint(
        observed, observed - timedelta(milliseconds=100),
        identifier or observed.isoformat(), "hot", 1, status, None, values,
    )


def overlay(bars=None, *, cutoff=None, quotes=None, received=None, symbol="TEST",
            day=DAY, raw_hash="a" * 64, requested_until=None, requested_from=None):
    bars = tuple(bars if bars is not None else (bar(9, 30, day=day, symbol=symbol),))
    cache = ObservationOverlayOHLCVCache(
        symbol, day, "Schwab", "schwabdev.Client.price_history",
        received or at(16, 5, day=day), requested_from or at(0, 0, day=day),
        requested_until or max((b.end_et for b in bars), default=at(9, 35, day=day)),
        raw_hash, tuple(sorted(bars, key=lambda item: item.start_et)),
    )
    return ObservationOverlayData(
        day, symbol, cutoff or at(9, 35, day=day), cache, bars, (),
        tuple(quotes if quotes is not None else (quote(9, 30, 1_000, day=day),)),
    )


def evaluate(source=None, **kwargs):
    source = source or overlay()
    kwargs.setdefault("session_open", at(9, 30, day=source.session_date))
    kwargs.setdefault("session_close", at(13, 0, day=source.session_date))
    return build_volume_indicator_snapshot(source, **kwargs)


class TestVolumeIndicatorCore(unittest.TestCase):
    def test_registered_dependency_consumes_volume_result(self):
        volume = calculate_regular_session_volume(350, 50, through_utc=at(9, 40))
        turnover = calculate_regular_session_turnover(volume, 1_000)
        self.assertEqual(volume.value, 300)
        self.assertEqual(turnover.value, 30)
        self.assertEqual(turnover.dependencies, (volume.definition_id,))
        self.assertEqual(INDICATOR_DEFINITIONS[turnover.definition_id].version, 2)
        self.assertEqual(volume.unit, "shares")
        self.assertEqual(turnover.unit, "percent")

    def test_zero_and_over_one_hundred_percent_are_valid(self):
        for total, expected in ((0, 0), (2_500, 250)):
            with self.subTest(total=total):
                value = calculate_regular_session_volume(total, 0, through_utc=at(9, 35))
                self.assertEqual(calculate_regular_session_turnover(value, 1_000).value, expected)

    def test_incompatible_volume_inputs_are_not_clamped_to_zero(self):
        for total, preopen in ((2, 3), (-1, 0), (True, 0), (1.5, 0), (None, 0)):
            with self.subTest(total=total, preopen=preopen):
                result = calculate_regular_session_volume(total, preopen, through_utc=at(9, 35))
                self.assertIsNone(result.value)
                self.assertEqual(result.status, "unavailable")

    def test_turnover_requires_named_versioned_dependency(self):
        volume = calculate_regular_session_volume(100, 0, through_utc=at(9, 35))
        with self.assertRaises(ValueError):
            calculate_regular_session_turnover(replace(volume, definition_id="other"), 1000)
        with self.assertRaises(ValueError):
            calculate_regular_session_turnover(replace(volume, definition_version=1), 1000)

    def test_missing_dependency_and_partial_quality_propagate(self):
        missing = calculate_regular_session_volume(
            None, None, through_utc=None, status="waiting", reason="Waiting for bars.",
        )
        self.assertEqual(calculate_regular_session_turnover(missing, 1000).status, "waiting")
        partial = calculate_regular_session_volume(
            200, 50, through_utc=at(9, 40), status="partial", reason="A bar is missing.",
        )
        result = calculate_regular_session_turnover(partial, 1000)
        self.assertEqual((result.value, result.status, result.reason),
                         (15, "partial", "A bar is missing."))


class TestVolumeIndicatorAdapter(unittest.TestCase):
    def test_subtraction_excludes_premarket_and_postmarket(self):
        bars = [bar(9, 25, 7)]
        for index in range(42):
            instant = at(9, 30) + timedelta(minutes=index * 5)
            bars.append(bar(instant.hour, instant.minute, 10))
        bars.append(bar(13, 0, 999))
        result = evaluate(overlay(bars, cutoff=at(13, 10)))
        self.assertEqual((result.total_completed_bar_volume,
                          result.preopen_completed_bar_volume,
                          result.volume.value), (427, 7, 420))
        self.assertEqual(result.turnover.value, 42)
        self.assertEqual(result.volume.status, "ready")
        self.assertEqual((result.regular_bar_count, result.expected_bar_count), (42, 42))
        self.assertEqual(result.volume.through_utc, at(13, 0).astimezone(UTC))

    def test_incomplete_and_future_bars_are_filtered(self):
        source = overlay([bar(9, 30, 100), bar(9, 35, 800)], cutoff=at(9, 39))
        result = evaluate(source)
        self.assertEqual(result.volume.value, 100)
        self.assertEqual(result.expected_bar_count, 1)
        self.assertEqual(result.regular_bar_count, 1)

    def test_historical_bar_completion_is_explicitly_modeled(self):
        source = overlay(received=at(16, 5))
        result = evaluate(source)
        self.assertEqual(result.volume.value, 100)
        self.assertEqual(result.availability_policy, "modeled_bar_completion")
        self.assertEqual(result.source_received_at_utc, at(16, 5).astimezone(UTC))

    def test_live_never_uses_a_snapshot_before_its_receipt(self):
        source = overlay(cutoff=at(9, 35), received=at(9, 35, 5))
        before = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 35, 4))
        after = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 35, 5))
        self.assertEqual(before.volume.status, "waiting")
        self.assertIsNone(before.volume.value)
        self.assertEqual(after.volume.value, 100)
        self.assertEqual(after.availability_policy, "recorded_receipt")

    def test_live_filters_bars_not_complete_at_receipt(self):
        source = overlay([bar(9, 30, 100), bar(9, 35, 800)],
                         cutoff=at(9, 40), received=at(9, 37))
        result = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 40))
        self.assertEqual(result.volume.value, 100)
        self.assertTrue(result.stale_tail)
        self.assertEqual(result.volume.status, "partial")

    def test_historical_evaluation_argument_cannot_bypass_seek_cutoff(self):
        source = overlay([bar(9, 30, 100), bar(9, 35, 800)], cutoff=at(9, 35))
        result = evaluate(source, evaluation_time_utc=at(9, 45))
        self.assertEqual(result.cutoff_utc, at(9, 35).astimezone(UTC))
        self.assertEqual(result.volume.value, 100)

    def test_missing_opening_and_middle_bars_are_sparse_reported_volume(self):
        result = evaluate(overlay([bar(9, 35, 20), bar(9, 45, 40)], cutoff=at(9, 50)))
        self.assertEqual(result.volume.value, 60)
        self.assertEqual(result.volume.status, "ready")
        self.assertEqual(result.turnover.status, "ready")
        self.assertEqual(result.omitted_interval_count, 2)
        self.assertIn("no reported volume", result.volume.reason)
        self.assertFalse(result.stale_tail)
        self.assertEqual(result.missing_intervals,
                         (at(9, 30).astimezone(UTC), at(9, 40).astimezone(UTC)))

    def test_stale_tail_is_distinguished_from_internal_gaps(self):
        source = overlay([bar(9, 30, 100), bar(9, 40, 300)], cutoff=at(9, 55))
        result = evaluate(source)
        self.assertEqual(result.volume.value, 400)
        self.assertEqual(result.omitted_interval_count, 1)
        self.assertTrue(result.stale_tail)
        self.assertEqual(len(result.missing_intervals), 3)
        self.assertIn("Latest 2 completed", result.volume.reason)

    def test_live_evaluation_clock_detects_tail_even_without_a_new_quote(self):
        source = overlay(cutoff=at(9, 35), received=at(9, 35))
        result = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 45))
        self.assertEqual(result.expected_bar_count, 3)
        self.assertTrue(result.stale_tail)
        self.assertEqual(result.volume.through_utc, at(9, 35).astimezone(UTC))

    def test_before_first_regular_bar_waits_instead_of_fabricating_zero(self):
        source = overlay([bar(9, 25, 100)], cutoff=at(9, 36))
        result = evaluate(source)
        self.assertIsNone(result.volume.value)
        self.assertEqual(result.volume.status, "waiting")
        self.assertEqual(result.expected_bar_count, 1)

    def test_omitted_trailing_bars_inside_request_are_supported_not_stale(self):
        source = overlay([bar(9, 30, 100)], cutoff=at(9, 50),
                         requested_until=at(9, 45, 12), received=at(9, 45, 15))
        result = evaluate(source, live_mode=True, evaluation_time_utc=at(9, 50))
        self.assertEqual(result.volume.value, 100)
        self.assertEqual(result.volume.through_utc, at(9, 45).astimezone(UTC))
        self.assertEqual(result.omitted_interval_count, 2)
        self.assertEqual(result.volume.status, "partial")
        self.assertTrue(result.stale_tail)
        historical = evaluate(source)
        self.assertEqual(historical.volume.through_utc, result.volume.through_utc)

    def test_replay_before_first_returned_regular_bar_waits(self):
        source = overlay([bar(9, 40, 100)], cutoff=at(9, 35),
                         requested_until=at(9, 45))
        self.assertIsNone(evaluate(source).volume.value)
        self.assertEqual(evaluate(source).volume.status, "waiting")
        self.assertEqual(evaluate(replace(source, replay_time_utc=at(9, 45))).volume.value, 100)

    def test_unrequested_opening_cannot_be_counted_as_zero(self):
        source = overlay([bar(9, 35, 100)], cutoff=at(9, 40), requested_from=at(9, 35))
        self.assertEqual(evaluate(source).volume.status, "unavailable")
        self.assertIsNone(evaluate(source).volume.value)

    def test_actual_zero_volume_bar_is_a_valid_zero(self):
        result = evaluate(overlay([bar(9, 30, 0)]))
        self.assertEqual((result.volume.value, result.turnover.value), (0, 0))
        self.assertEqual(result.volume.status, "ready")

    def test_missing_or_invalid_schedule_is_unavailable(self):
        source = overlay()
        for values in ({}, {"session_open": at(9, 30)},
                       {"session_open": at(13, 0), "session_close": at(9, 30)},
                       {"session_open": at(9, 31), "session_close": at(13, 0)},
                       {"session_open": at(9, 30).replace(tzinfo=None),
                        "session_close": at(13, 0)}):
            with self.subTest(values=values):
                result = build_volume_indicator_snapshot(source, **values)
                self.assertEqual(result.volume.status, "unavailable")
                self.assertIsNone(result.volume.value)

    def test_missing_cache_and_before_open_are_waiting(self):
        source = overlay()
        self.assertEqual(evaluate(replace(source, cache=None)).volume.status, "waiting")
        self.assertEqual(evaluate(replace(source, replay_time_utc=at(9, 20))).volume.status,
                         "waiting")

    def test_latest_valid_shares_reference_has_provenance(self):
        source = overlay(quotes=(quote(9, 30, 1000, identifier="first"),
                                 quote(9, 34, 2000.0, identifier="last")))
        result = evaluate(source)
        self.assertEqual(result.shares_outstanding, 2000)
        self.assertEqual(result.turnover.value, 5)
        self.assertEqual(result.shares_acquisition_id, "last")
        self.assertEqual(result.shares_observed_at_utc, at(9, 34).astimezone(UTC))

    def test_missing_shares_carries_with_original_same_session_provenance(self):
        source = overlay(quotes=(quote(9, 30, 1000, identifier="reference"),
                                 quote(9, 32), quote(9, 34, None)))
        result = evaluate(source)
        self.assertEqual(result.shares_outstanding, 1000)
        self.assertEqual(result.shares_acquisition_id, "reference")
        self.assertEqual(result.shares_observed_at_utc, at(9, 30).astimezone(UTC))

    def test_invalid_newer_shares_does_not_resurrect_older_value(self):
        for invalid in (0, -1, True, 1.5, float("nan"), float("inf"), "1000"):
            with self.subTest(invalid=invalid):
                source = overlay(quotes=(quote(9, 30, 1000),
                                         quote(9, 33, invalid, identifier="invalid"),
                                         quote(9, 34)))
                result = evaluate(source)
                self.assertEqual(result.volume.value, 100)
                self.assertIsNone(result.turnover.value)
                self.assertEqual(result.turnover.status, "unavailable")
                self.assertEqual(result.shares_acquisition_id, "invalid")

    def test_new_valid_reference_recovers_from_invalid_reference(self):
        source = overlay(quotes=(quote(9, 30, 0), quote(9, 34, 1000)))
        self.assertEqual(evaluate(source).turnover.value, 10)

    def test_future_and_prior_session_shares_are_not_used(self):
        source = overlay(quotes=(quote(9, 30, 1000, day=DAY - timedelta(days=1)),
                                 quote(9, 36, 2000)))
        result = evaluate(source)
        self.assertEqual(result.volume.value, 100)
        self.assertIsNone(result.turnover.value)
        self.assertIsNone(result.shares_outstanding)

    def test_repeats_corrections_and_backward_seek_do_not_accumulate(self):
        source = overlay([bar(9, 30, 100), bar(9, 35, 200)], cutoff=at(9, 40))
        first = evaluate(source)
        self.assertEqual(evaluate(source), first)
        corrected = overlay([bar(9, 30, 125), bar(9, 35, 200)],
                            cutoff=at(9, 40), raw_hash="b" * 64)
        self.assertEqual(evaluate(corrected).volume.value, 325)
        self.assertNotEqual(first.source_id, evaluate(corrected).source_id)
        self.assertEqual(evaluate(replace(source, replay_time_utc=at(9, 35))).volume.value, 100)
        self.assertEqual(evaluate(source).volume.value, 300)

    def test_symbol_and_session_switches_are_isolated(self):
        first = evaluate(overlay())
        other_day = DAY + timedelta(days=3)
        other = overlay([bar(9, 30, 300, symbol="OTHER", day=other_day)],
                        symbol="OTHER", day=other_day,
                        quotes=(quote(9, 30, 600, day=other_day),))
        second = evaluate(other)
        self.assertEqual((first.symbol, first.volume.value, first.turnover.value),
                         ("TEST", 100, 10))
        self.assertEqual((second.symbol, second.volume.value, second.turnover.value),
                         ("OTHER", 300, 50))
        self.assertEqual(evaluate(overlay()), first)

    def test_mismatched_cache_or_visible_bars_cannot_contaminate_symbol(self):
        source = overlay()
        self.assertEqual(evaluate(replace(source, symbol="OTHER")).volume.status, "unavailable")
        changed = replace(source, candles=(bar(9, 30, 999),))
        self.assertEqual(evaluate(changed).volume.status, "unavailable")
        duplicate = replace(source, candles=source.candles + source.candles)
        self.assertEqual(evaluate(duplicate).volume.status, "unavailable")


if __name__ == "__main__":
    unittest.main()
