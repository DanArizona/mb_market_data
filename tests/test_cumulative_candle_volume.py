"""Compiled cumulative volume versus the existing selected-symbol adapter."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.indicator_candle_volume import CumulativeCandleVolume
from test_volume_indicators import DAY, at, bar, overlay, evaluate


class TestCumulativeCandleVolume(unittest.TestCase):
    def compile(self, source, *, closing=None):
        return CumulativeCandleVolume.from_cache(
            symbol=source.symbol, session_date=source.session_date,
            session_open=at(9, 30), session_close=closing or at(13, 0),
            cache=source.cache,
        )

    def parity(self, state, source, cutoff, *, live_mode=False, closing=None):
        actual = state.evaluate(at=cutoff, live_mode=live_mode)
        expected = evaluate(
            replace(source, replay_time_utc=cutoff), live_mode=live_mode,
            session_close=closing or at(13, 0),
        )
        self.assertEqual(actual.overnight, expected.overnight.volume)
        self.assertEqual(actual.regular, expected.volume)
        self.assertEqual(state.source_id, expected.source_id)
        self.assertEqual(state.received, expected.source_received_at_utc)
        return actual

    def test_every_completed_boundary_on_sparse_short_session(self):
        source = overlay([bar(0, 0, 10), bar(8, 45, 20), bar(9, 25, 0),
                          bar(9, 35, 100), bar(10, 0, 0), bar(12, 55, 200),
                          bar(13, 0, 999)], requested_until=at(13, 5))
        state = self.compile(source)
        for i in range(159):
            cutoff = at(0, 0) + timedelta(minutes=5*i, seconds=3)
            with self.subTest(cutoff=cutoff):
                self.parity(state, source, cutoff)
        final = self.parity(state, source, at(13, 10))
        self.assertEqual(final.overnight.value, 30)
        self.assertEqual(final.regular.value, 300)
        self.assertEqual(len(state.prefix_volume), 157)

    def test_receipt_gate_and_stale_tail_on_normal_session(self):
        source = overlay([bar(9, 25, 30), bar(9, 30, 100), bar(9, 35, 800)],
                         requested_until=at(9, 40), received=at(9, 37))
        closing = at(16, 0)
        state = self.compile(source, closing=closing)
        for live in (False, True):
            for cutoff in (at(9, 29), at(9, 35), at(9, 37), at(9, 40), at(16, 1)):
                self.parity(state, source, cutoff, live_mode=live, closing=closing)
        result = state.evaluate(at=at(9, 40), live_mode=True)
        self.assertEqual((result.regular.value, result.regular.status), (100, "partial"))
        self.assertEqual(len(state.prefix_count), 193)

    def test_empty_and_zero_are_distinct(self):
        for candles in ([], [bar(9, 30, 0)], [bar(9, 25, 0)]):
            source = overlay(candles, requested_until=at(9, 40))
            state = self.compile(source)
            for cutoff in (at(9, 30), at(9, 35), at(9, 40)):
                self.parity(state, source, cutoff)
        source = overlay([bar(9, 30, 0)])
        state = self.compile(source)
        self.assertIsNone(state.evaluate(at=at(9, 30)).overnight.value)
        self.assertEqual(state.evaluate(at=at(9, 35)).overnight.value, 0)
        self.assertEqual(state.evaluate(at=at(9, 35)).regular.value, 0)

    def test_no_source_and_request_prefix_limitations(self):
        full = overlay([bar(9, 30, 10)])
        sources = (
            replace(full, cache=None, candles=()),
            overlay([bar(9, 30, 10)], requested_from=at(9, 30)),
            overlay([bar(9, 35, 10)], requested_from=at(9, 35)),
        )
        for source in sources:
            for cutoff in (at(9, 29), at(9, 30), at(9, 40)):
                self.parity(self.compile(source), source, cutoff)

    def test_replacement_is_not_append_and_old_state_unchanged(self):
        a = overlay([bar(9, 25, 100), bar(9, 30, 200), bar(9, 35, 500)])
        b = overlay([bar(9, 25, 80), bar(9, 30, 150)],
                    requested_until=at(9, 40), raw_hash="b"*64)
        old, new = self.compile(a), self.compile(b)
        before = self.parity(old, a, at(9, 40))
        corrected = self.parity(new, b, at(9, 40))
        self.assertEqual((before.overnight.value, before.regular.value), (100, 700))
        self.assertEqual((corrected.overnight.value, corrected.regular.value), (80, 150))
        self.assertNotEqual(old.source_id, new.source_id)
        self.assertEqual(old.evaluate(at=at(9, 40)), before)
        self.assertEqual(new.evaluate(at=at(9, 40)), corrected)

    def test_invalid_identity_and_schedule_rejected(self):
        source = overlay()
        for kwargs in (
            {"symbol": "OTHER"},
            {"session_close": at(9, 0)},
            {"session_open": at(9, 31)},
            {"session_open": at(9, 30).replace(tzinfo=None)},
            {"session_date": DAY + timedelta(days=1)},
        ):
            args = dict(symbol=source.symbol, session_date=DAY,
                        session_open=at(9, 30), session_close=at(13, 0), cache=source.cache)
            args.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CumulativeCandleVolume.from_cache(**args)


if __name__ == "__main__":
    unittest.main()
