"""Incremental state versus the existing full-prefix quote calculations."""
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch

from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, INITIAL_TARGETS, RAW_TARGET, NORMALIZED_TARGET, PRICE_TARGETS,
    VOLUME_TARGETS, OVERNIGHT_TURNOVER_TARGET, REGULAR_VOLUME_TARGET,
    REGULAR_TURNOVER_TARGET, RELATIVE_VOLUME_TARGET,
)
from mb_market_data.observation_overlay import MembershipBand, ObservationOverlayProjector
from mb_market_data.price_range_indicators import build_price_range_snapshot
from mb_market_data.quote_volume_indicators import build_quote_counter_snapshot, ROLLING_SECONDS_OPTIONS
from mb_market_data.quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import StoredAcquisition, StoredQuoteObservation
from mb_market_data.sampling_membership import SamplingHierarchyRevision
from test_volume_indicators import DAY, at, bar, overlay as candle_overlay
from test_indicator_dashboard import full_day_history_baseline, history_baseline
from mb_market_data.overlay_indicators import build_volume_indicator_snapshot, _shares_reference

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from inspect_incremental_quote_engine import evaluate_events


OPEN = at(9,30)
CLOSE = at(13,0)
BOUNDS = (OPEN,CLOSE)


def sample(receipt, volume=1000, prices=(10,12,9), *, status="quote", realtime=1, provider=None):
    timestamp = provider or receipt
    ms = int(timestamp.timestamp()*1000) if timestamp else None
    return receipt, {
        "quote_total_volume":volume,"quote_open_price":prices[0],
        "quote_high_price":prices[1],"quote_low_price":prices[2],
        "quote_time_ms":ms,"quote_trade_time_ms":ms,"regular_market_trade_time_ms":ms,
        "realtime":realtime,"shares_outstanding":1000,
    },status


class TestIncrementalQuoteEngine(unittest.TestCase):
    def setUp(self):
        self.serial=0

    def membership(self, revision=0, *, when=OPEN, uni=("AAA","BBB"), focus=(), hot=()):
        return MembershipRevisionEvent(SamplingHierarchyRevision(
            session_date=DAY,revision=revision,effective_at=when,uni_symbols=uni,
            focus_symbols=focus,hot_symbols=hot,source="offline incremental fixture",
        ))

    def engine(self, *, uni=("AAA","BBB"), **kwargs):
        engine=IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,session_close=CLOSE,**kwargs)
        engine.apply(self.membership(uni=uni))
        return engine

    def event(self, available, readings, *, revision=0, channel="uni", scheduled=None, run="synthetic"):
        self.serial+=1
        identity=f"acq-{self.serial:06d}"
        scheduled=scheduled or min((r[0] for r in readings.values() if r[0] is not None),default=available)
        header=StoredAcquisition(
            acquisition_id=identity,run_id=run,channel=channel,channel_revision=revision,
            session_date=DAY,slot_id=identity,scheduled_at_utc=scheduled,dispatched_at_utc=scheduled,
            completed_at_utc=available,request_count=1,batch_size=400,
            requested_symbol_count=len(readings),unexpected_symbols=(),content_sha256="fixture",
        )
        return QuoteAcquisitionEvent(header,tuple(
            StoredQuoteObservation(
                acquisition_id=identity,channel=channel,channel_revision=revision,scheduled_at_utc=scheduled,
                symbol=symbol,ordinal=i,status=status,detail=None,schwab_batch_number=1,
                request_started_at_utc=scheduled,response_received_at_utc=receipt,values=values,
            )
            for i,(symbol,(receipt,values,status)) in enumerate(readings.items())
        ))

    def oracle(self,symbol="AAA",poll_seconds_by_run=None):
        p=ObservationOverlayProjector(cache=None,symbol=symbol,session_date=DAY,poll_seconds_by_run=poll_seconds_by_run)
        p.apply(self.membership())
        return p

    def assert_parity(self,engine,projector,instant,symbol="AAA"):
        observed=engine.evaluate(symbol,at=instant)
        overlay=projector.snapshot(instant)
        counter=build_quote_counter_snapshot(
            overlay,bounds=BOUNDS,cutoff=instant,shares_outstanding=1000,shares_reason="",
            rolling_seconds=engine.rolling_seconds,
        )
        ranges=build_price_range_snapshot(overlay,bounds=BOUNDS,cutoff=instant)
        self.assertEqual(observed.rolling,counter.rolling)
        self.assertEqual(observed.price_ranges,ranges)
        return observed

    def test_membership_roster_and_only_affected_symbols_are_updated(self):
        engine=self.engine()
        self.assertEqual(engine.active_symbols,("AAA","BBB"))
        self.assertEqual(engine.evaluate("AAA").rolling.volume.status,"waiting")
        t=at(9,31)
        event=self.event(t,{"AAA":sample(t,1200),"BBB":sample(t,900,(20,24,18))})
        self.assertEqual(engine.apply(event),("AAA","BBB"))
        b=engine.evaluate("BBB")
        t+=timedelta(seconds=2)
        self.assertEqual(engine.apply(self.event(t,{"AAA":sample(t,1300)})),("AAA",))
        self.assertEqual(engine.evaluate("BBB").observed_outcomes,b.observed_outcomes)
        self.assertEqual(engine.evaluate("BBB").price_ranges.reference,b.price_ranges.reference)
        self.assertEqual(engine.evaluate("AAA").rolling.volume.value,100)

    def test_promotion_demotion_late_acquisition_and_readmission(self):
        engine=self.engine()
        t=at(9,31)
        self.assertEqual(engine.apply(self.membership(1,when=t,uni=("AAA","BBB","CCC"),focus=("CCC",),hot=("CCC",))),("CCC",))
        t+=timedelta(seconds=1)
        engine.apply(self.event(t,{"CCC":sample(t,1200)},revision=1,channel="hot"))
        self.assertEqual(engine.evaluate("CCC").tier,MembershipBand.HOT)
        engine.apply(self.membership(2,when=t+timedelta(seconds=1),uni=("AAA","BBB")))
        self.assertEqual(engine.active_symbols,("AAA","BBB"))
        t+=timedelta(seconds=2)
        engine.apply(self.event(t,{"CCC":sample(t-timedelta(seconds=2),1200)},revision=1,channel="hot"))
        self.assertEqual(engine.evaluate("CCC").tier,MembershipBand.OUTSIDE_UNI)
        self.assertEqual(engine.evaluate("CCC").observed_outcomes,2)
        engine.apply(self.membership(3,when=t+timedelta(seconds=1),uni=("AAA","BBB","CCC"),focus=("CCC",)))
        t+=timedelta(seconds=3)
        engine.apply(self.event(t,{"CCC":sample(t,1300)},revision=3,channel="focus"))
        result=engine.evaluate("CCC")
        self.assertEqual(result.tier,MembershipBand.FOCUS)
        self.assertEqual(result.observed_outcomes,3)
        self.assertEqual(result.rolling.volume.value,100)

    def test_all_windows_match_full_prefix_with_overlap_conflicts_and_decreases(self):
        start=OPEN+timedelta(seconds=1)
        events=[]
        for i in range(190):
            receipt=start+timedelta(seconds=2*i)
            volume=1000+10*i
            if i==10: volume=900  # a decrease must not poison later clean windows
            events.append(self.event(receipt,{"AAA":sample(receipt,volume)}))
        last=events[-1].available_at_utc
        # Older receipt completed late, then equal-receipt conflicting values.
        events.append(self.event(last+timedelta(seconds=1),
                                 {"AAA":sample(last-timedelta(seconds=3),500)}))
        events.append(self.event(last+timedelta(seconds=2),{"AAA":sample(last,4000)}))
        events.append(self.event(last+timedelta(seconds=3),{"AAA":sample(None,status="request_error")}))
        for seconds in ROLLING_SECONDS_OPTIONS:
            with self.subTest(seconds=seconds):
                engine=self.engine(rolling_seconds=seconds)
                projector=self.oracle()
                for event in events:
                    engine.apply(event)
                    projector.apply(event)
                    self.assert_parity(engine,projector,event.available_at_utc)

    def test_old_predecessor_preserves_gap_quality_and_late_older_input(self):
        engine=self.engine()
        projector=self.oracle()
        a=at(9,31)
        b=at(10,0)
        for event in (
            self.event(a,{"AAA":sample(a,1000)}),
            self.event(b,{"AAA":sample(b,2000)}),
            self.event(b+timedelta(seconds=1),{"AAA":sample(a-timedelta(seconds=5),800)}),
        ):
            engine.apply(event);projector.apply(event)
            result=self.assert_parity(engine,projector,event.available_at_utc)
        self.assertEqual(result.rolling.volume.status,"unavailable")
        self.assertIn("more than 5 seconds before",result.rolling.volume.reason)
        self.assertEqual(result.retained_counter_samples,2)

    def test_earlier_receipt_can_refine_expanding_opening_reference(self):
        engine=self.engine()
        projector=self.oracle()
        t=OPEN+timedelta(seconds=3)
        a=self.event(t,{"AAA":sample(t,1200)})
        b=self.event(t+timedelta(seconds=1),
                     {"AAA":sample(OPEN+timedelta(milliseconds=500),1000,
                                   provider=OPEN-timedelta(seconds=1))})
        for event in (a,b):
            engine.apply(event);projector.apply(event)
        result=self.assert_parity(engine,projector,b.available_at_utc)
        self.assertEqual(result.rolling.window_mode,"opening_provisional")
        self.assertEqual(result.rolling.volume.value,200)
        self.assertEqual(result.rolling.volume.status,"ready")

    def test_price_reference_narrowing_old_receipts_and_fallback(self):
        cadence={"synthetic":(2,6,12,16,22,26,32,36,42,46,52,56)}
        engine=self.engine(poll_seconds_by_run=cadence)
        projector=self.oracle(poll_seconds_by_run=cadence)
        t=at(10,0)
        events=(
            self.event(t,{"AAA":sample(t,1000,(10,15,8))}),
            self.event(t+timedelta(seconds=2),{"AAA":sample(t+timedelta(seconds=2),1050,(10,12,9))}),
            self.event(t+timedelta(seconds=3),{"AAA":sample(t+timedelta(seconds=1),1025,(10,20,5))}),
            self.event(t+timedelta(seconds=4),{"AAA":sample(None,status="request_error")}),
        )
        for event in events:
            engine.apply(event);projector.apply(event)
            result=self.assert_parity(engine,projector,event.available_at_utc)
        self.assertEqual(result.price_ranges.range.value,30)
        self.assertEqual(result.price_ranges.range.status,"partial")
        self.assertEqual(result.price_ranges.reference.freshness_seconds,11)
        self.assertEqual(result.price_ranges.reference.received_at_utc,t+timedelta(seconds=2))

    def test_time_only_evaluation_ages_results_without_new_observations(self):
        engine=self.engine()
        projector=self.oracle()
        for t,v in ((at(10,0),1000),(at(10,1),1200)):
            event=self.event(t,{"AAA":sample(t,v)})
            engine.apply(event);projector.apply(event)
        self.assertEqual(engine.evaluate("AAA").rolling.volume.status,"ready")
        later=at(10,1,36)
        result=self.assert_parity(engine,projector,later)
        self.assertEqual(result.rolling.volume.status,"partial")
        self.assertEqual(result.price_ranges.range.status,"partial")
        self.assertEqual(result.rolling.volume.value,200)
        self.assertEqual(result.observed_outcomes,2)

    def test_no_valid_sample_preserves_independent_price_readiness(self):
        engine=self.engine()
        projector=self.oracle()
        t=at(9,31)
        event=self.event(t,{"AAA":sample(t,None)})
        engine.apply(event);projector.apply(event)
        result=self.assert_parity(engine,projector,t)
        self.assertEqual(result.rolling.volume.status,"unavailable")
        self.assertEqual(result.price_ranges.range.status,"ready")

    def test_bounded_window_after_many_samples(self):
        engine=self.engine(rolling_seconds=300)
        projector=self.oracle()
        start=OPEN+timedelta(seconds=1)
        for i in range(1000):
            t=start+timedelta(seconds=2*i)
            event=self.event(t,{"AAA":sample(t,1000+i)})
            engine.apply(event);projector.apply(event)
        result=self.assert_parity(engine,projector,t)
        self.assertEqual(result.observed_outcomes,1000)
        self.assertLessEqual(result.retained_counter_samples,152)
        self.assertEqual(result.rolling.volume.value,150)
        self.assertEqual(result.rolling.sample_count,151)

    def test_target_selection_does_not_retain_unneeded_counter_samples(self):
        engine=self.engine(active_targets=(PRICE_TARGETS[0],))
        t=at(9,31)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        result=engine.evaluate("AAA")
        self.assertEqual(tuple(result.results),(PRICE_TARGETS[0],))
        self.assertIsNone(result.rolling)
        self.assertEqual(result.retained_counter_samples,0)
        self.assertEqual(result.price_ranges.range.value,30)
        with self.assertRaises(ValueError):
            self.engine(active_targets=("unknown",))

    def test_invalid_batch_identity_fails_before_symbol_mutation_and_duplicate_rejected(self):
        engine=self.engine()
        t=at(9,31)
        event=self.event(t,{"AAA":sample(t),"BBB":sample(t)})
        wrong=replace(event.observations[1],channel_revision=9)
        malformed=replace(event,observations=(event.observations[0],wrong))
        with self.assertRaises(ValueError):
            engine.apply(malformed)
        self.assertEqual(engine.evaluate("AAA").observed_outcomes,0)
        engine.apply(event)
        with self.assertRaises(ValueError):
            engine.apply(event)
        self.assertEqual(engine.evaluate("AAA").observed_outcomes,1)
        with self.assertRaises(ValueError):
            engine.evaluate("AAA",at=t-timedelta(seconds=1))
        with self.assertRaises(ValueError):
            engine.apply(self.membership(2,when=t+timedelta(seconds=1)))

    def test_uni_sized_roster_does_not_reprocess_unaffected_symbols(self):
        symbols=tuple(f"S{i:03d}" for i in range(600))
        engine=self.engine(uni=symbols,active_targets=(RAW_TARGET,))
        t=at(9,31)
        engine.apply(self.event(t,{s:sample(t) for s in symbols}))
        t+=timedelta(seconds=1)
        affected=engine.apply(self.event(t,{s:sample(t,1100) for s in symbols[:30]}))
        self.assertEqual(affected,symbols[:30])
        self.assertEqual(len(engine.tracked_symbols),600)
        self.assertEqual(engine.evaluate(symbols[29]).observed_outcomes,2)
        self.assertEqual(engine.evaluate(symbols[30]).observed_outcomes,1)
        self.assertIsNone(engine.evaluate(symbols[0]).price_ranges)


    def assert_share_parity(self, engine, projector, instant, symbol="AAA"):
        actual = engine.evaluate(symbol, at=instant).shares_reference
        expected = _shares_reference(projector.snapshot(instant), instant)
        self.assertEqual(
            (actual.value, actual.observed_at_utc, actual.acquisition_id, actual.reason),
            expected,
        )
        return actual

    def test_incremental_shares_reference_matches_full_prefix(self):
        engine = self.engine()
        projector = self.oracle()
        initial = self.assert_share_parity(engine, projector, OPEN)
        self.assertIsNone(initial.value)
        self.assertIsNone(initial.observed_at_utc)
        t = at(9,31)
        # Null/absent or failed quote: retain the last statement.
        # An explicitly invalid value invalidates it; a valid one restores it.
        statements = (
            (1000, "quote", 1),
            (1000, "quote", 1),
            (None, "quote", 1),
            (2000, "request_error", 1),
            (0, "quote", 1),
            (None, "quote", 1),
            (True, "quote", 1),
            (123.5, "quote", 1),
            (2000.0, "quote", 0),
            (2500, "quote", 1),
        )
        expected_values = (1000,1000,1000,1000,None,None,None,None,2000,2500)
        retained = []
        for i, (raw,status,realtime) in enumerate(statements):
            when = t + timedelta(seconds=i)
            receipt, values, _ = sample(when, status=status, realtime=realtime)
            values["shares_outstanding"] = raw
            event = self.event(when, {"AAA": (receipt,values,status)})
            engine.apply(event)
            projector.apply(event)
            result = self.assert_share_parity(engine, projector, when)
            self.assertEqual(result.value, expected_values[i])
            retained.append(result)
        self.assertEqual(retained[0].value, retained[1].value)
        self.assertNotEqual(retained[0].acquisition_id, retained[1].acquisition_id)
        self.assertIs(retained[1], retained[2])
        self.assertIs(retained[2], retained[3])
        self.assertIs(retained[4], retained[5])
        self.assertIsNone(engine.evaluate("BBB").shares_reference.value)
        self.assertEqual(retained[0].value, 1000)  # immutable past snapshot

    def test_shares_reference_equal_availability_uses_acquisition_identity(self):
        engine = IncrementalQuoteEngine(session_date=DAY, session_open=OPEN, session_close=CLOSE)
        projector = ObservationOverlayProjector(cache=None,symbol="AAA",session_date=DAY)
        membership = self.membership(focus=("AAA",))
        engine.apply(membership)
        projector.apply(membership)
        t = at(9,31)
        def reading(shares):
            receipt, values, status = sample(t)
            values["shares_outstanding"] = shares
            return receipt,values,status
        # Engine event order is channel then ID at equal availability.
        # The reference oracle uses availability then acquisition ID.
        uni = self.event(t, {"AAA":reading(1000)}, channel="uni")
        focus = self.event(t, {"AAA":reading(2000)}, channel="focus")
        for event in (focus,uni):
            engine.apply(event)
            projector.apply(event)
            result = self.assert_share_parity(engine,projector,t)
        self.assertEqual(result.value, 2000)
        self.assertEqual(result.acquisition_id,focus.acquisition.acquisition_id)

    def test_shares_reference_retained_across_membership_and_new_session_reset(self):
        engine = self.engine(active_targets=(RAW_TARGET,))
        t = at(9,31)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        reference = engine.evaluate("AAA").shares_reference
        self.assertEqual(reference.value,1000)
        engine.apply(self.membership(1,when=t+timedelta(seconds=1),uni=("BBB",)))
        self.assertEqual(engine.evaluate("AAA").tier,MembershipBand.OUTSIDE_UNI)
        self.assertIs(engine.evaluate("AAA").shares_reference,reference)
        engine.apply(self.membership(2,when=t+timedelta(seconds=2),focus=("AAA",)))
        self.assertEqual(engine.evaluate("AAA").tier,MembershipBand.FOCUS)
        self.assertIs(engine.evaluate("AAA").shares_reference,reference)
        # A fresh engine does not inherit prior-session references.
        new_engine = self.engine(active_targets=(RAW_TARGET,))
        self.assertIsNone(new_engine.evaluate("AAA").shares_reference.value)

    def candle_fixture(self, *, targets=VOLUME_TARGETS, live_mode=False):
        engine = self.engine(active_targets=targets, live_mode=live_mode)
        projector = self.oracle()
        return engine, projector

    def candle_parity(self, engine, projector, source, baseline, instant, *, error=None):
        actual = engine.evaluate("AAA", at=instant)
        visible = replace(source, replay_time_utc=instant,
                          quote_points=projector.snapshot(instant).quote_points)
        expected = build_volume_indicator_snapshot(
            visible, session_open=OPEN, session_close=CLOSE,
            baseline=baseline, baseline_error=error, live_mode=engine.live_mode,
            rolling_seconds=engine.rolling_seconds,
        )
        targets = dict(zip(VOLUME_TARGETS, (expected.overnight.turnover, expected.volume,
                                            expected.turnover, expected.relative_volume)))
        for target, result in targets.items():
            if target in engine.active_targets:
                self.assertEqual(actual.results[target], result, target)
        self.assertEqual(actual.candle_inputs.overnight, expected.overnight.volume)
        self.assertEqual(actual.candle_inputs.regular, expected.volume)
        self.assertEqual(actual.candle_source_id, expected.source_id)
        self.assertEqual(actual.candle_received_at_utc, expected.source_received_at_utc)
        if RELATIVE_VOLUME_TARGET in engine.active_targets:
            self.assertEqual(actual.cumulative_history_point, expected.baseline_point)
        return actual

    def volume_source(self, *, received=None):
        return candle_overlay([
            bar(9,25,200,symbol="AAA"), bar(9,30,100,symbol="AAA"),
            bar(9,35,200,symbol="AAA"),
        ], symbol="AAA", requested_until=at(9,40), received=received, quotes=())

    def test_candle_targets_full_prefix_parity_and_source_replacement(self):
        engine, projector = self.candle_fixture()
        source = self.volume_source()
        baseline = history_baseline("AAA")
        engine.update_candle_volume("AAA", source.cache)
        engine.update_history_reference("AAA", baseline)
        for instant in (OPEN, at(9,30,1), at(9,35), at(9,40), at(9,45)):
            if instant != OPEN:
                event = self.event(instant, {"AAA":sample(instant)})
                engine.apply(event)
                projector.apply(event)
            actual = self.candle_parity(engine, projector, source, baseline, instant)
        self.assertEqual(tuple(actual.results), VOLUME_TARGETS)
        self.assertIsNone(actual.rolling)
        self.assertIsNone(actual.price_ranges)
        self.assertEqual(actual.retained_counter_samples, 0)
        self.assertEqual(actual.results[REGULAR_VOLUME_TARGET].value, 300)
        self.assertEqual(actual.results[RELATIVE_VOLUME_TARGET].value, 1.5)
        self.assertEqual(actual.results[RELATIVE_VOLUME_TARGET].status, "partial")

        corrected = candle_overlay([bar(9,25,150,symbol="AAA"),bar(9,30,50,symbol="AAA")],
            symbol="AAA", requested_until=at(9,40), raw_hash="b"*64, quotes=())
        engine.update_candle_volume("AAA", corrected.cache, at=at(9,46))
        updated = self.candle_parity(engine, projector, corrected, baseline, at(9,46))
        self.assertEqual(updated.results[REGULAR_VOLUME_TARGET].value, 50)
        self.assertEqual(updated.results[OVERNIGHT_TURNOVER_TARGET].value, 15)
        self.assertNotEqual(updated.candle_source_id, actual.candle_source_id)
        self.assertEqual(actual.results[REGULAR_VOLUME_TARGET].value, 300)

    def test_turnover_reuses_results_on_equal_share_statements(self):
        engine, projector = self.candle_fixture()
        source = self.volume_source()
        baseline = history_baseline("AAA")
        engine.update_candle_volume("AAA", source.cache)
        engine.update_history_reference("AAA", baseline)
        from mb_market_data.indicator_core import calculate_overnight_share_turnover, calculate_regular_session_turnover
        with patch("mb_market_data.incremental_quote_engine.calculate_overnight_share_turnover",
                   wraps=calculate_overnight_share_turnover) as ov_calc, patch(
                   "mb_market_data.incremental_quote_engine.calculate_regular_session_turnover",
                   wraps=calculate_regular_session_turnover) as reg_calc:
            snapshots = []
            for second, shares in ((1,1000),(2,1000),(3,None),(4,2000),(5,0),(6,2000)):
                t = at(9,35,second)
                receipt, values, status = sample(t)
                values["shares_outstanding"] = shares
                event = self.event(t,{"AAA":(receipt,values,status)})
                engine.apply(event)
                projector.apply(event)
                snapshots.append(self.candle_parity(engine,projector,source,baseline,t))
            self.assertEqual(ov_calc.call_count,4)
            self.assertEqual(reg_calc.call_count,4)
            self.assertIs(snapshots[0].candle_inputs,snapshots[1].candle_inputs)
            self.assertIs(snapshots[0].results[OVERNIGHT_TURNOVER_TARGET],
                          snapshots[2].results[OVERNIGHT_TURNOVER_TARGET])
            self.assertNotEqual(snapshots[0].shares_reference.acquisition_id,
                                snapshots[1].shares_reference.acquisition_id)
            self.assertEqual(snapshots[3].results[OVERNIGHT_TURNOVER_TARGET].value,10)
            self.assertIsNone(snapshots[4].results[REGULAR_TURNOVER_TARGET].value)
            self.assertEqual(snapshots[5].results[REGULAR_TURNOVER_TARGET].value,5)
            # A new completed boundary changes regular volume, not overnight.
            self.candle_parity(engine,projector,source,baseline,at(9,40))
            self.assertEqual(ov_calc.call_count,4)
            self.assertEqual(reg_calc.call_count,5)

    def test_relative_target_only_and_history_replacement(self):
        engine, projector = self.candle_fixture(targets=(RELATIVE_VOLUME_TARGET,))
        source = self.volume_source()
        baseline = history_baseline("AAA")
        engine.update_candle_volume("AAA", source.cache)
        before = self.candle_parity(engine,projector,source,None,at(9,35))
        self.assertEqual(before.results[RELATIVE_VOLUME_TARGET].status,"waiting")
        engine.update_history_reference("AAA",baseline,at=at(9,35))
        ready = self.candle_parity(engine,projector,source,baseline,at(9,35))
        self.assertEqual(ready.results[RELATIVE_VOLUME_TARGET].value,2)
        replacement = history_baseline("AAA",first=200)
        engine.update_history_reference("AAA",replacement,at=at(9,36))
        updated = self.candle_parity(engine,projector,source,replacement,at(9,36))
        self.assertEqual(tuple(updated.results),(RELATIVE_VOLUME_TARGET,))
        self.assertEqual(updated.results[RELATIVE_VOLUME_TARGET].value,.5)
        engine.update_history_reference("AAA",None,at=at(9,37),error="catalog unavailable")
        failed = self.candle_parity(engine,projector,source,None,at(9,37),error="catalog unavailable")
        self.assertEqual(failed.results[RELATIVE_VOLUME_TARGET].status,"unavailable")
        self.assertIsNone(failed.results[RELATIVE_VOLUME_TARGET].value)

    def test_live_candle_receipt_and_input_watermark(self):
        engine, projector = self.candle_fixture(live_mode=True)
        source = self.volume_source(received=at(9,35,5))
        baseline = replace(history_baseline("AAA"), prepared_at_utc=at(9,35,10))
        with self.assertRaises(ValueError):
            engine.update_candle_volume("AAA",source.cache,at=at(9,35,4))
        missing = replace(source,cache=None,candles=())
        self.candle_parity(engine,projector,missing,None,at(9,35,4))
        engine.update_candle_volume("AAA",source.cache,at=at(9,35,5))
        engine.update_history_reference("AAA",baseline,at=at(9,35,5))
        early = self.candle_parity(engine,projector,source,baseline,at(9,35,5))
        self.assertEqual(early.results[RELATIVE_VOLUME_TARGET].status,"waiting")
        self.assertIsNone(early.cumulative_history_reference)
        later = self.candle_parity(engine,projector,source,baseline,at(9,35,10))
        self.assertEqual(later.results[RELATIVE_VOLUME_TARGET].value,2)
        self.assertIsNotNone(later.cumulative_history_reference)
        with self.assertRaises(ValueError):
            engine.apply(self.event(at(9,35,4),{"AAA":sample(at(9,35,4))}))
        with self.assertRaises(ValueError):
            engine.evaluate("AAA",at=at(9,35,4))
        with self.assertRaises(ValueError):
            engine.update_history_reference("AAA",baseline,at=at(9,35,4))
        engine.update_candle_volume("AAA",None,at=at(9,36))
        result = self.candle_parity(engine,projector,missing,baseline,at(9,36))
        self.assertIsNone(result.candle_source_id)
        self.assertEqual(result.results[REGULAR_VOLUME_TARGET].status,"waiting")

    def test_opt_in_targets_preserve_persistence_boundary_and_old_defaults(self):
        from mb_market_data.indicator_series_store import configuration
        ordinary = self.engine()
        self.assertEqual(ordinary.active_targets, INITIAL_TARGETS)
        self.assertIsNone(ordinary.evaluate("AAA").candle_inputs)
        with self.assertRaises(ValueError):
            ordinary.update_candle_volume("AAA",self.volume_source().cache)
        with self.assertRaises(ValueError):
            configuration(session_date=DAY,session_open=OPEN,session_close=CLOSE,
                          rolling_seconds=60,active_targets=VOLUME_TARGETS,
                          source_identity={"fixture":True},implementation_identity={"fixture":True})
        engine, projector = self.candle_fixture(targets=(*INITIAL_TARGETS,*VOLUME_TARGETS))
        source = self.volume_source()
        baseline = history_baseline("AAA")
        engine.update_candle_volume("AAA",source.cache)
        engine.update_history_reference("AAA",baseline)
        t = at(9,35)
        event = self.event(t,{"AAA":sample(t)})
        engine.apply(event)
        projector.apply(event)
        actual = self.candle_parity(engine,projector,source,baseline,t)
        self.assertEqual(tuple(actual.results),(*INITIAL_TARGETS,*VOLUME_TARGETS))
        self.assertIsNotNone(actual.rolling)
        self.assertIsNotNone(actual.price_ranges)
        self.assertIn("shortened",actual.history_reference.reason)

    def test_candle_inputs_retained_through_membership_and_isolated_by_symbol(self):
        engine, projector = self.candle_fixture()
        source = self.volume_source()
        engine.update_candle_volume("AAA",source.cache)
        engine.update_history_reference("AAA",history_baseline("AAA"))
        before = engine.evaluate("AAA",at=at(9,35))
        other = engine.evaluate("BBB",at=at(9,35))
        self.assertIsNone(other.candle_source_id)
        self.assertEqual(other.results[REGULAR_VOLUME_TARGET].status,"waiting")
        engine.apply(self.membership(1,when=at(9,36),uni=("BBB",)))
        removed = engine.evaluate("AAA")
        self.assertEqual(removed.tier,MembershipBand.OUTSIDE_UNI)
        self.assertEqual(removed.candle_source_id,before.candle_source_id)
        engine.apply(self.membership(2,when=at(9,37),focus=("AAA",)))
        returned = engine.evaluate("AAA")
        self.assertEqual(returned.tier,MembershipBand.FOCUS)
        self.assertEqual(returned.results[RELATIVE_VOLUME_TARGET],before.results[RELATIVE_VOLUME_TARGET])
        self.assertEqual(returned.candle_source_id,before.candle_source_id)
        new_engine = self.engine(active_targets=VOLUME_TARGETS)
        self.assertIsNone(new_engine.evaluate("AAA").candle_source_id)

    def test_saved_candle_probe_exact_boundary_and_numeric_coverage(self):
        from inspect_incremental_candle_indicators import compare_candle_events
        source = self.volume_source()
        baseline = history_baseline("AAA")
        events = [self.membership(),
                  self.event(at(9,31), {"AAA":sample(at(9,31))})]
        for shares in (2000,3000):
            receipt, values, status = sample(at(9,35))
            values["shares_outstanding"] = shares
            events.append(self.event(at(9,35), {"AAA":(receipt,values,status)}))
        # Both equal-time acquisitions must be visible at 09:35. The close
        # must be included even when no event arrives there.
        report = compare_candle_events(iter(events), day=DAY, bounds=BOUNDS,
            lookup=lambda symbol,day:baseline, caches={"AAA":source.cache},
            poll_seconds_by_run={}, checkpoint_minutes=5)
        self.assertEqual(report["result"],"PASS")
        self.assertEqual(report["compared_checkpoints_by_symbol"],{"AAA":42})
        self.assertEqual(report["mismatches"],0)
        self.assertEqual(report["quote_observations"],3)
        self.assertEqual(report["final_comparisons"]["AAA"]["shares_outstanding"],3000)
        self.assertEqual(report["final_comparisons"]["AAA"]["results"][REGULAR_VOLUME_TARGET]["value"],300)
        self.assertTrue(all(report["numeric_comparisons_by_target"].values()))
        self.assertFalse(report["persistence_tested"])

    def test_saved_candle_probe_missing_history_is_not_numeric_pass(self):
        from inspect_incremental_candle_indicators import compare_candle_events
        source = self.volume_source()
        events = [self.membership(),
                  self.event(at(9,31), {"AAA":sample(at(9,31))})]
        report = compare_candle_events(iter(events), day=DAY, bounds=BOUNDS,
            lookup=lambda symbol,day:None, caches={"AAA":source.cache},
            poll_seconds_by_run={}, checkpoint_minutes=35)
        self.assertEqual(report["result"],"INCOMPLETE")
        self.assertEqual(report["mismatches"],0)
        self.assertEqual(report["targets_without_numeric_comparisons"],[RELATIVE_VOLUME_TARGET])
        self.assertEqual(report["compared_checkpoints_by_symbol"],{"AAA":6})

    def candle_series_fixture(self):
        from mb_market_data.indicator_candle_series import candle_configuration
        engine, _ = self.candle_fixture()
        source = self.volume_source()
        engine.update_candle_volume("AAA",source.cache)
        engine.update_history_reference("AAA",history_baseline("AAA"))
        config = candle_configuration(session_date=DAY,session_open=OPEN,session_close=CLOSE,
            symbols=("AAA",),source_identity={"fixture":"fixed"},
            implementation_identity={"fixture":"v1"})
        return engine,source,config

    def append_candle_snapshot(self,writer,engine,at_,eid,kind="quote"):
        return writer.append(event_id=eid,kind=kind,at=at_,source_hash="fixture:"+eid,
                             snapshots=(engine.evaluate("AAA",at=at_),))

    def test_change_only_candle_series_and_as_of_readback(self):
        from mb_market_data.indicator_candle_series import CandleSeriesWriter, CandleSeriesReader, verify_candle_generation
        engine,source,config = self.candle_series_fixture()
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            with CandleSeriesWriter(path,config=config,commit_events=2) as writer:
                self.assertEqual(self.append_candle_snapshot(writer,engine,OPEN,"open","membership"),4)
                for second,shares,expected in ((0,1000,4),(1,1000,0),(2,2000,2)):
                    t = at(9,35,second)
                    receipt,values,status = sample(t)
                    values["shares_outstanding"] = shares
                    engine.apply(self.event(t,{"AAA":(receipt,values,status)}))
                    self.assertEqual(self.append_candle_snapshot(writer,engine,t,f"q{second}"),expected)
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,40),"b40","boundary"),3)
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,45),"b45","boundary"),3)
                summary = writer.finish()
            self.assertEqual(summary["events"],6)
            self.assertEqual(summary["evaluations"],6)
            self.assertEqual(summary["points"],16)
            self.assertEqual(summary["suppressed_points"],8)
            self.assertEqual(verify_candle_generation(path),summary)
            reader = CandleSeriesReader(path)
            points = list(reader.iter_series("AAA",OVERNIGHT_TURNOVER_TARGET))
            self.assertEqual([p.result.value for p in points],[None,20,10])
            self.assertEqual(points[1].provenance["shares"]["value"],1000)
            self.assertEqual(points[2].provenance["shares"]["value"],2000)
            self.assertEqual(points[2].event_id,"q2")
            self.assertEqual(reader.as_of("AAA",OVERNIGHT_TURNOVER_TARGET,at(9,44)),points[2])
            self.assertEqual(list(reader.iter_series("AAA",OVERNIGHT_TURNOVER_TARGET,start=at(9,40))),[])
            self.assertIsNone(reader.as_of("AAA",OVERNIGHT_TURNOVER_TARGET,at(9,29)))
            last = reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,45))
            self.assertEqual(last.result.status,"partial")
            self.assertEqual(last.result.through_utc,at(9,40))
            self.assertEqual(last.result.value,300)

    def test_change_only_candle_series_records_relevant_provenance_and_tier(self):
        from mb_market_data.indicator_candle_series import CandleSeriesWriter, CandleSeriesReader
        engine,source,config = self.candle_series_fixture()
        t = at(9,35)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                self.assertEqual(self.append_candle_snapshot(writer,engine,t,"q"),4)
                # Numerically identical candles with a different source hash
                # are a different input generation, and all four retain it.
                engine.update_candle_volume("AAA",replace(source.cache,source_payload_sha256="b"*64),at=at(9,36))
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,36),"c","input"),4)
                baseline = replace(history_baseline("AAA"),source_fingerprint="e"*64)
                engine.update_history_reference("AAA",baseline,at=at(9,37))
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,37),"h","input"),1)
                engine.apply(self.membership(1,when=at(9,38),focus=("AAA",)))
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,38),"m","membership"),4)
                engine.update_candle_volume("AAA",None,at=at(9,39))
                self.assertEqual(self.append_candle_snapshot(writer,engine,at(9,39),"missing","input"),4)
                writer.finish()
            reader = CandleSeriesReader(path)
            relative = list(reader.iter_series("AAA",RELATIVE_VOLUME_TARGET))
            self.assertEqual([p.event_id for p in relative],["q","c","h","m","missing"])
            self.assertEqual(relative[1].result.value,relative[2].result.value)
            self.assertEqual(relative[2].provenance["history"]["source_fingerprint"],"e"*64)
            self.assertEqual(relative[3].tier,"focus")
            self.assertIsNone(relative[4].result.value)
            self.assertIsNone(relative[4].provenance["candle_source_id"])
            self.assertEqual([p.event_id for p in reader.iter_series("AAA",REGULAR_VOLUME_TARGET)],
                             ["q","c","m","missing"])

    def test_candle_series_independent_rebuild_and_corruption_detection(self):
        from mb_market_data.indicator_candle_series import CandleSeriesWriter, verify_candle_generation
        engine,source,config = self.candle_series_fixture()
        t = at(9,35)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        snapshots = (engine.evaluate("AAA"),)
        with TemporaryDirectory() as folder:
            paths = [Path(folder)/f"{i}.sqlite3" for i in range(2)]
            summaries = []
            for index,path in enumerate(paths):
                with CandleSeriesWriter(path,config=config,commit_events=index+1) as writer:
                    writer.append(event_id="q",kind="quote",at=t,source_hash="same",snapshots=snapshots)
                    summaries.append(writer.finish())
            self.assertEqual(summaries[0],summaries[1])
            with closing(sqlite3.connect(paths[1])) as db:
                with db:
                    db.execute("UPDATE points SET value=123 WHERE definition_id=?",(REGULAR_VOLUME_TARGET,))
            with self.assertRaises(ValueError):
                verify_candle_generation(paths[1])
            self.assertEqual(verify_candle_generation(paths[0]),summaries[0])

    def test_candle_series_incomplete_files_and_existing_file_protection(self):
        from mb_market_data.indicator_candle_series import CandleSeriesWriter, CandleSeriesReader
        engine,source,config = self.candle_series_fixture()
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            earlier = engine.evaluate("AAA",at=OPEN)
            t = at(9,35)
            engine.apply(self.event(t,{"AAA":sample(t)}))
            with CandleSeriesWriter(path,config=config,commit_events=1) as writer:
                self.append_candle_snapshot(writer,engine,t,"current")
                # A fresh evaluation before the engine watermark fails before
                # append is entered; it cannot exercise the writer's guard.
                # Submit a valid, previously captured snapshot directly.
                with self.assertRaisesRegex(ValueError,"Invalid or out-of-order publication event"):
                    writer.append(event_id="old",kind="membership",at=OPEN,
                                  source_hash="fixture:old",snapshots=(earlier,))
                self.assertTrue(writer.failed)
                with self.assertRaisesRegex(ValueError,"writer is closed or failed"):
                    writer.finish()
            saved = path.read_bytes()
            with self.assertRaises(ValueError):
                CandleSeriesReader(path)
            with self.assertRaises(FileExistsError):
                CandleSeriesWriter(path,config=config)
            self.assertEqual(path.read_bytes(),saved)

    def test_candle_series_rejects_duplicate_event_or_invalid_snapshot(self):
        from mb_market_data.indicator_candle_series import CandleSeriesWriter
        engine,source,config = self.candle_series_fixture()
        snapshot = engine.evaluate("AAA")
        with TemporaryDirectory() as folder:
            path = Path(folder)/"duplicate.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                writer.append(event_id="same",kind="membership",at=OPEN,
                              source_hash="fixture",snapshots=(snapshot,))
                with self.assertRaises(sqlite3.IntegrityError):
                    writer.append(event_id="same",kind="membership",at=OPEN,
                                  source_hash="fixture",snapshots=(snapshot,))
            with CandleSeriesWriter(Path(folder)/"wrong.sqlite3",config=config) as writer:
                with self.assertRaises(ValueError):
                    writer.append(event_id="bad",kind="quote",at=at(9,35),
                                  source_hash="fixture",snapshots=(snapshot,))

    def candle_replay_fixture(self):
        from persist_candle_indicator_series import input_manifest,SCHEDULE
        from mb_market_data.indicator_candle_series import candle_configuration
        source = self.volume_source()
        pinned = {"AAA":(source.cache,history_baseline("AAA"),None)}
        # AAA joins at 09:35, after the initial roster. Both equal-time
        # quote events must be applied before the 09:35 boundary.
        events = [self.membership(uni=("BBB",)),
                  self.membership(1,when=at(9,35),uni=("AAA","BBB"),focus=("AAA",))]
        for shares in (1000,2000):
            receipt,values,status = sample(at(9,35))
            values["shares_outstanding"] = shares
            events.append(self.event(at(9,35),{"AAA":(receipt,values,status)},
                                     revision=1,channel="focus"))
        events.append(self.event(at(9,35,1),{"BBB":sample(at(9,35,1))},revision=1))
        events.append(self.membership(2,when=at(9,45),uni=("BBB",)))
        config = candle_configuration(session_date=DAY,session_open=OPEN,session_close=CLOSE,
            symbols=("AAA",),source_identity={"inputs":input_manifest(pinned),"schedule":SCHEDULE},
            implementation_identity={"fixture":"v1"})
        return events,pinned,config

    def test_candle_replay_driver_boundary_order_and_change_readback(self):
        from persist_candle_indicator_series import persist_candle_events,check_readback
        from mb_market_data.indicator_candle_series import CandleSeriesWriter,CandleSeriesReader
        events,pinned,config = self.candle_replay_fixture()
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,
                                        session_close=CLOSE,active_targets=VOLUME_TARGETS)
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                report,expected = persist_candle_events(iter(events),engine=engine,writer=writer,pinned=pinned)
                summary = writer.finish()
            self.assertEqual(report["source_events"],6)
            self.assertEqual(report["boundary_events"],42)
            self.assertEqual(summary["events"],48)
            self.assertEqual(report["selected_quote_observations"],{"AAA":2})
            self.assertEqual(summary["candidate_points"],summary["evaluations"]*4)
            self.assertGreater(summary["suppressed_points"],0)
            self.assertEqual(expected[0][0],at(9,35))
            reader = CandleSeriesReader(path)
            point = reader.as_of("AAA",OVERNIGHT_TURNOVER_TARGET,at(9,35))
            self.assertEqual(point.result.value,10)
            self.assertEqual(point.provenance["shares"]["value"],2000)
            self.assertEqual(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(13,0)).tier,"outside_uni")
            self.assertIsNone(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,34)))
            with closing(sqlite3.connect(path)) as db:
                kinds = [row[0] for row in db.execute(
                    "SELECT kind FROM events WHERE evaluated_us=? ORDER BY event_no",
                    (int(at(9,35).timestamp()*1000000),))]
            self.assertEqual(kinds,["membership","quote","quote","boundary"])
            checks = check_readback(path,expected,("AAA",))
            self.assertEqual(checks["readback_mismatches"],0)
            self.assertTrue(all(n==42 for n in checks["numeric_boundary_comparisons_by_target"].values()))

    def test_candle_replay_driver_independent_rebuild(self):
        from persist_candle_indicator_series import persist_candle_events
        from mb_market_data.indicator_candle_series import CandleSeriesWriter
        events,pinned,config = self.candle_replay_fixture()
        summaries = []
        with TemporaryDirectory() as folder:
            for index in range(2):
                engine = IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,
                                                session_close=CLOSE,active_targets=VOLUME_TARGETS)
                with CandleSeriesWriter(Path(folder)/f"{index}.sqlite3",config=config,
                                        commit_events=index+1) as writer:
                    persist_candle_events(iter(events),engine=engine,writer=writer,pinned=pinned)
                    summaries.append(writer.finish())
            self.assertEqual(summaries[0],summaries[1])

    def test_candle_replay_driver_pins_inputs_and_rejects_changed_manifest(self):
        from persist_candle_indicator_series import persist_candle_events
        from mb_market_data.indicator_candle_series import CandleSeriesWriter,CandleSeriesReader
        events,pinned,config = self.candle_replay_fixture()
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,
                                        session_close=CLOSE,active_targets=VOLUME_TARGETS)
        cache,baseline,error = pinned["AAA"]
        changed = {"AAA":(replace(cache,source_payload_sha256="b"*64),baseline,error)}
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                with self.assertRaisesRegex(ValueError,"pinned inputs differ"):
                    persist_candle_events(iter(events),engine=engine,writer=writer,pinned=changed)
            with self.assertRaises(ValueError):
                CandleSeriesReader(path)

    def test_candle_replay_readback_missing_history_is_not_numeric_coverage(self):
        from persist_candle_indicator_series import persist_candle_events,check_readback,input_manifest,SCHEDULE
        from mb_market_data.indicator_candle_series import CandleSeriesWriter,candle_configuration
        events,pinned,config = self.candle_replay_fixture()
        pinned = {"AAA":(pinned["AAA"][0],None,None)}
        config = candle_configuration(session_date=DAY,session_open=OPEN,session_close=CLOSE,
            symbols=("AAA",),source_identity={"inputs":input_manifest(pinned),"schedule":SCHEDULE},
            implementation_identity={"fixture":"v1"})
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,
                                        session_close=CLOSE,active_targets=VOLUME_TARGETS)
        with TemporaryDirectory() as folder:
            path = Path(folder)/"series.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                report,expected = persist_candle_events(iter(events),engine=engine,writer=writer,pinned=pinned)
                writer.finish()
            checks = check_readback(path,expected,("AAA",))
            self.assertEqual(checks["readback_mismatches"],0)
            self.assertEqual(checks["numeric_boundary_comparisons_by_target"][RELATIVE_VOLUME_TARGET],0)
            self.assertEqual(checks["numeric_boundary_comparisons_by_target"][REGULAR_VOLUME_TARGET],42)

    def normalization_fixture(self, *, live_mode=False, close=None, targets=INITIAL_TARGETS):
        # Normal-length synthetic schedule on the fixture date is intentional.
        close=close or at(16,0)
        engine=IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,session_close=close,
                                      live_mode=live_mode,active_targets=targets)
        projector=self.oracle()
        engine.apply(self.membership())
        for t,v in ((at(10,0),1000),(at(10,1),1200)):
            event=self.event(t,{"AAA":sample(t,v)})
            engine.apply(event);projector.apply(event)
        return engine,projector,close

    def assert_normalized_parity(self,engine,projector,close,baseline=None,error=None,instant=None):
        instant=instant or engine.watermark
        actual=engine.evaluate("AAA",at=instant)
        expected=build_volume_indicator_snapshot(projector.snapshot(instant),session_open=OPEN,
            session_close=close,baseline=baseline,baseline_error=error,live_mode=engine.live_mode,
            rolling_seconds=engine.rolling_seconds)
        self.assertEqual(actual.results[NORMALIZED_TARGET],expected.rolling_daily_ratio)
        self.assertEqual(actual.rolling_daily_point,expected.rolling_daily_point)
        return actual

    def test_normalization_replacement_and_invalidation_do_not_rescan_quotes(self):
        engine,projector,close=self.normalization_fixture()
        missing=self.assert_normalized_parity(engine,projector,close)
        self.assertEqual(missing.results[NORMALIZED_TARGET].status,"waiting")
        self.assertEqual(missing.rolling.volume.value,200)
        baseline=full_day_history_baseline()
        engine.update_history_reference("AAA",baseline)
        ready=self.assert_normalized_parity(engine,projector,close,baseline)
        self.assertAlmostEqual(ready.results[NORMALIZED_TARGET].value,.02)
        updated=full_day_history_baseline(daily_median=20_000)
        engine.update_history_reference("AAA",updated)
        result=self.assert_normalized_parity(engine,projector,close,updated)
        self.assertAlmostEqual(result.results[NORMALIZED_TARGET].value,.01)
        self.assertEqual(result.rolling,ready.rolling)
        self.assertEqual(result.observed_outcomes,2)
        engine.update_history_reference("AAA",None,error="catalog unavailable")
        failed=self.assert_normalized_parity(engine,projector,close,error="catalog unavailable")
        self.assertEqual(failed.results[NORMALIZED_TARGET].status,"unavailable")
        self.assertEqual(failed.rolling.volume.value,200)
        engine.update_history_reference("AAA",None)
        self.assertEqual(self.assert_normalized_parity(engine,projector,close).results[NORMALIZED_TARGET].status,"waiting")

    def test_live_preparation_timestamp_and_explicit_update_boundary(self):
        engine,projector,close=self.normalization_fixture(live_mode=True)
        baseline=replace(full_day_history_baseline(),prepared_at_utc=at(10,1,2))
        engine.update_history_reference("AAA",baseline)
        before=self.assert_normalized_parity(engine,projector,close,baseline)
        self.assertEqual(before.results[NORMALIZED_TARGET].status,"waiting")
        self.assertIsNone(before.history_reference)
        self.assertIsNone(before.rolling_daily_point)
        after=self.assert_normalized_parity(engine,projector,close,baseline,instant=at(10,1,2))
        self.assertEqual(after.results[NORMALIZED_TARGET].status,"ready")
        self.assertEqual(after.rolling_daily_point.median_volume,10_000)
        engine.update_history_reference("AAA",None,at=at(10,1,3))
        with self.assertRaises(ValueError):
            engine.evaluate("AAA",at=at(10,1,2))
        with self.assertRaises(ValueError):
            engine.apply(self.event(at(10,1,2),{"AAA":sample(at(10,1,2),1250)}))
        self.assertEqual(engine.evaluate("AAA").results[NORMALIZED_TARGET].status,"waiting")

    def test_history_identity_coverage_and_zero_denominator(self):
        engine,projector,close=self.normalization_fixture()
        baseline=full_day_history_baseline()
        point=replace(baseline.points[-1],contributing_sessions=29,missing_sessions=(DAY-timedelta(days=1),))
        for invalid in (replace(baseline,symbol="BBB"),replace(baseline,definition_version=1),
                        replace(baseline,volume_basis="other"),
                        replace(baseline,points=baseline.points[:-1]+(point,)),
                        full_day_history_baseline(daily_median=0)):
            with self.subTest(invalid=invalid.reason,median=invalid.points[-1].median_volume):
                engine.update_history_reference("AAA",invalid)
                result=self.assert_normalized_parity(engine,projector,close,invalid)
                self.assertEqual(result.results[NORMALIZED_TARGET].status,"unavailable")
                self.assertIsNone(result.results[NORMALIZED_TARGET].value)
                self.assertEqual(result.rolling.volume.value,200)

    def test_shortened_target_does_not_use_short_close_as_daily_median(self):
        engine,projector,close=self.normalization_fixture(close=CLOSE)
        baseline=history_baseline()
        engine.update_history_reference("AAA",baseline)
        result=self.assert_normalized_parity(engine,projector,close,baseline)
        self.assertEqual(result.results[NORMALIZED_TARGET].status,"unavailable")
        self.assertIn("shortened",result.results[NORMALIZED_TARGET].reason)

    def test_normalized_only_target_activates_rolling_dependency(self):
        engine,projector,close=self.normalization_fixture(targets=(NORMALIZED_TARGET,))
        baseline=full_day_history_baseline()
        engine.update_history_reference("AAA",baseline)
        result=self.assert_normalized_parity(engine,projector,close,baseline)
        self.assertEqual(tuple(result.results),(NORMALIZED_TARGET,))
        self.assertEqual(result.rolling.volume.value,200)
        self.assertIsNone(result.price_ranges)

    def test_alternate_candle_input_calculates_and_replaces_without_provider_calls(self):
        from mb_market_data.indicator_inputs import CandleBasis, CandleInputSnapshot
        basis = CandleBasis("Alternate", "alternate_whole_share_unadjusted_v1")
        engine = self.engine(active_targets=VOLUME_TARGETS, live_mode=True, candle_basis=basis)
        baseline = replace(history_baseline("AAA"),provider=basis.provider,volume_basis=basis.volume_basis)
        engine.update_history_reference("AAA",baseline)
        source = self.volume_source().cache
        snap = CandleInputSnapshot(basis,"AAA",DAY,at(0,0),at(9,40),at(9,40,5),
                                   "a"*64,source.candles)
        event = self.event(at(9,40,4),{"AAA":sample(at(9,40,4))})
        engine.apply(event)
        with self.assertRaises(ValueError):
            engine.update_candle_input("AAA",snap,at=at(9,40,4))
        engine.update_candle_input("AAA",snap,at=at(9,40,5))
        first = engine.evaluate("AAA")
        self.assertEqual([first.results[t].value for t in VOLUME_TARGETS],[20,300,30,1.5])
        self.assertIn(basis.volume_basis,first.candle_source_id)
        corrected = replace(snap,received_at_utc=at(9,41),source_payload_sha256="b"*64,
                            candles=(source.candles[0],replace(source.candles[1],volume=50),source.candles[2]))
        engine.update_candle_input("AAA",corrected,at=at(9,41))
        next_result = engine.evaluate("AAA")
        self.assertEqual(next_result.results[REGULAR_VOLUME_TARGET].value,250)
        self.assertEqual(next_result.results[RELATIVE_VOLUME_TARGET].value,1.25)
        self.assertNotEqual(next_result.candle_source_id,first.candle_source_id)
        self.assertEqual(first.results[REGULAR_VOLUME_TARGET].value,300)
        with self.assertRaises(ValueError):
            engine.evaluate("AAA",at=at(9,40,5))
        engine.update_candle_input("AAA",None,at=at(9,42))
        self.assertIsNone(engine.evaluate("AAA").results[REGULAR_VOLUME_TARGET].value)

    def test_alternate_candle_input_rejects_cross_basis_and_unverified_coverage(self):
        from mb_market_data.indicator_inputs import CandleBasis, CandleInputSnapshot, SCHWAB_CANDLE_BASIS
        basis = CandleBasis("Alternate","alternate_whole_share_unadjusted_v1")
        engine = self.engine(active_targets=VOLUME_TARGETS,candle_basis=basis)
        source = self.volume_source().cache
        snap = CandleInputSnapshot(basis,"AAA",DAY,at(0,0),at(9,40),at(9,40,5),
                                   "a"*64,source.candles)
        for changes in (dict(covered_end_utc=at(9,35)),dict(received_at_utc=at(9,39)),
                        dict(covered_start_utc=at(0,1)),dict(candles=source.candles[::-1]),
                        dict(candles=source.candles+(source.candles[-1],)),dict(symbol="BBB"),
                        dict(source_payload_sha256="not a hash")):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(snap,**changes)
        with self.assertRaises(ValueError):
            engine.update_candle_input("AAA",replace(snap,basis=SCHWAB_CANDLE_BASIS))
        with self.assertRaises(ValueError):
            engine.update_candle_volume("AAA",source)
        engine.update_candle_input("AAA",snap)
        engine.update_history_reference("AAA",history_baseline("AAA"))
        result = engine.evaluate("AAA",at=at(9,40,5))
        self.assertEqual(result.results[REGULAR_VOLUME_TARGET].value,300)
        self.assertIsNone(result.results[RELATIVE_VOLUME_TARGET].value)
        self.assertEqual(result.results[RELATIVE_VOLUME_TARGET].status,"unavailable")
        engine.update_history_reference("AAA",replace(history_baseline("AAA"),provider=basis.provider,
                                                      volume_basis=basis.volume_basis))
        self.assertEqual(engine.evaluate("AAA",at=at(9,40,5)).results[RELATIVE_VOLUME_TARGET].value,1.5)
        limited = replace(snap,covered_end_utc=at(9,35),candles=source.candles[:2])
        engine.update_candle_input("AAA",limited)
        result = engine.evaluate("AAA",at=at(9,40,5)).results[REGULAR_VOLUME_TARGET]
        self.assertEqual((result.value,result.status,result.through_utc),(100,"partial",at(9,35)))

    def test_alternate_history_reference_normalizes_unchanged_quote_inputs(self):
        from mb_market_data.indicator_inputs import CandleBasis
        basis = CandleBasis("Alternate","alternate_whole_share_unadjusted_v1")
        engine = IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,session_close=at(16,0),
                                        active_targets=INITIAL_TARGETS,candle_basis=basis)
        engine.apply(self.membership())
        for instant,v in ((at(10,0),1000),(at(10,1),1200)):
            engine.apply(self.event(instant,{"AAA":sample(instant,v)}))
        baseline = full_day_history_baseline()
        engine.update_history_reference("AAA",baseline)
        first = engine.evaluate("AAA")
        self.assertEqual(first.results[NORMALIZED_TARGET].status,"unavailable")
        engine.update_history_reference("AAA",replace(baseline,provider=basis.provider,volume_basis=basis.volume_basis))
        second = engine.evaluate("AAA")
        self.assertAlmostEqual(second.results[NORMALIZED_TARGET].value,.02)
        self.assertEqual(first.rolling,second.rolling)
        self.assertEqual(first.price_ranges,second.price_ranges)

    def test_fractional_candles_exact_accumulation_and_fractional_median(self):
        from mb_market_data.indicator_inputs import CandleInputBar, CandleInputSnapshot, CandleBasis
        basis = CandleBasis("Alternate","decimal_microshares_test_v1")
        engine = self.engine(active_targets=VOLUME_TARGETS, live_mode=True, candle_basis=basis)
        baseline = history_baseline("AAA", second=150.2500005)
        baseline = replace(baseline,provider=basis.provider,volume_basis=basis.volume_basis)
        engine.update_history_reference("AAA",baseline)
        t = at(9,40,5)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        # A large preopen prefix must not swallow tiny regular-session volume.
        pre = 2_000_000_000_000_000
        candles = (
            CandleInputBar("AAA",at(9,25),10,11,9,10,pre),
            CandleInputBar("AAA",at(9,30),10,11,9,10,100_000_001),
            CandleInputBar("AAA",at(9,35),10,11,9,10,50_250_000),
        )
        snapshot = CandleInputSnapshot(basis,"AAA",DAY,at(0,0),at(9,40),t,"a"*64,candles)
        engine.update_candle_input("AAA",snapshot)
        actual = engine.evaluate("AAA")
        self.assertEqual(actual.candle_inputs.overnight.value,2_000_000_000)
        self.assertEqual(actual.results[REGULAR_VOLUME_TARGET].value,150.250001)
        self.assertAlmostEqual(actual.results[REGULAR_TURNOVER_TARGET].value,15.0250001)
        self.assertAlmostEqual(actual.results[RELATIVE_VOLUME_TARGET].value,150.250001/150.2500005)
        self.assertEqual(actual.results[RELATIVE_VOLUME_TARGET].status,"ready")
        self.assertIn(basis.volume_basis,actual.candle_source_id)

    def test_fractional_series_round_trip_and_correction(self):
        from mb_market_data.indicator_inputs import CandleInputBar, CandleInputSnapshot, CandleBasis
        from mb_market_data.indicator_candle_series import CandleSeriesWriter, CandleSeriesReader, verify_candle_generation, candle_configuration
        basis = CandleBasis("Alternate","decimal_microshares_test_v1")
        engine = self.engine(active_targets=VOLUME_TARGETS, live_mode=True, candle_basis=basis)
        baseline = replace(history_baseline("AAA",first=25.1250005),provider=basis.provider,volume_basis=basis.volume_basis)
        engine.update_history_reference("AAA",baseline)
        t = at(9,35,5)
        engine.apply(self.event(t,{"AAA":sample(t)}))
        candles = (CandleInputBar("AAA",at(9,25),10,11,9,10,2_500_001),
                   CandleInputBar("AAA",at(9,30),10,11,9,10,25_125_001))
        snapshot = CandleInputSnapshot(basis,"AAA",DAY,at(0,0),at(9,35),t,"a"*64,candles)
        engine.update_candle_input("AAA",snapshot)
        first = engine.evaluate("AAA")
        self.assertEqual(first.candle_inputs.overnight.value,2.500001)
        self.assertAlmostEqual(first.results[OVERNIGHT_TURNOVER_TARGET].value,.2500001)
        self.assertEqual(first.results[REGULAR_VOLUME_TARGET].value,25.125001)
        self.assertAlmostEqual(first.results[RELATIVE_VOLUME_TARGET].value,25.125001/25.1250005)
        config = candle_configuration(session_date=DAY,session_open=OPEN,session_close=CLOSE,
            symbols=("AAA",),source_identity={"basis":basis.volume_basis,"provider":basis.provider},
            implementation_identity={"fixture":"microshares"})
        with TemporaryDirectory() as folder:
            path = Path(folder)/"fractional.sqlite3"
            with CandleSeriesWriter(path,config=config) as writer:
                self.assertEqual(self.append_candle_snapshot(writer,engine,t,"first","input"),4)
                next_time=at(9,36)
                corrected=replace(snapshot,received_at_utc=next_time,source_payload_sha256="b"*64,
                                  candles=(candles[0],replace(candles[1],volume_micros=25_125_002)))
                engine.update_candle_input("AAA",corrected,at=next_time)
                self.assertEqual(self.append_candle_snapshot(writer,engine,next_time,"corrected","input"),4)
                summary=writer.finish()
            self.assertEqual(verify_candle_generation(path),summary)
            reader=CandleSeriesReader(path)
            points=list(reader.iter_series("AAA",REGULAR_VOLUME_TARGET))
            self.assertEqual([p.result.value for p in points],[25.125001,25.125002])
            self.assertEqual(reader.as_of("AAA",REGULAR_VOLUME_TARGET,t),points[0])
            self.assertIn(basis.volume_basis,points[1].provenance["candle_source_id"])
            relative=reader.as_of("AAA",RELATIVE_VOLUME_TARGET,next_time)
            self.assertEqual(relative.provenance["history"]["point"]["median_volume"],25.1250005)
            self.assertAlmostEqual(relative.result.value,25.125002/25.1250005)

    def test_fractional_daily_reference_keeps_quote_counters_integral(self):
        from mb_market_data.indicator_inputs import CandleBasis
        from mb_market_data.indicator_core import valid_volume_count
        basis = CandleBasis("Alternate","decimal_microshares_test_v1")
        engine=IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,session_close=at(16,0),
                                      active_targets=INITIAL_TARGETS,candle_basis=basis)
        engine.apply(self.membership())
        for instant,v in ((at(10,0),1000),(at(10,1),1200)):
            engine.apply(self.event(instant,{"AAA":sample(instant,v)}))
        baseline=replace(full_day_history_baseline(daily_median=10_000.1250005),
                         provider=basis.provider,volume_basis=basis.volume_basis)
        engine.update_history_reference("AAA",baseline)
        result=engine.evaluate("AAA")
        self.assertEqual(result.rolling.volume.value,200)
        self.assertAlmostEqual(result.results[NORMALIZED_TARGET].value,200/10_000.1250005)
        self.assertIsNone(valid_volume_count(12.125))

    def test_normalized_history_drives_existing_daily_and_same_time_indicators(self):
        from test_normalized_history import request_fixture, snapshot_fixture, prepare, BASIS
        from mb_market_data.indicator_inputs import CandleInputBar, CandleInputSnapshot
        request = request_fixture(DAY)
        baseline = prepare(request, snapshot_fixture(request))
        engine=IncrementalQuoteEngine(session_date=DAY,session_open=OPEN,session_close=at(16,0),
                                      active_targets=(*INITIAL_TARGETS,*VOLUME_TARGETS),
                                      candle_basis=BASIS,live_mode=True)
        engine.apply(self.membership())
        engine.update_history_reference("AAA",baseline)
        for instant,v in ((at(10,0),1000),(at(10,1),1200)):
            engine.apply(self.event(instant,{"AAA":sample(instant,v)}))
        t=at(10,1)
        candles=(CandleInputBar("AAA",at(9,25),10,11,9,10,125_001),
                 CandleInputBar("AAA",at(9,30),10,11,9,10,6_000_029))
        source=CandleInputSnapshot(BASIS,"AAA",DAY,at(0,0),at(10,0),t,"a"*64,candles)
        engine.update_candle_input("AAA",source,at=t)
        result=engine.evaluate("AAA")
        self.assertEqual(result.results[REGULAR_VOLUME_TARGET].value,6.000029)
        self.assertEqual(result.results[RELATIVE_VOLUME_TARGET].status,"ready")
        self.assertAlmostEqual(result.results[RELATIVE_VOLUME_TARGET].value,2.0)
        self.assertAlmostEqual(result.results[NORMALIZED_TARGET].value,200/3.0000145)
        self.assertAlmostEqual(result.results[OVERNIGHT_TURNOVER_TARGET].value,.0125001)
        self.assertEqual(result.cumulative_history_point.median_volume,3.0000145)
        self.assertEqual(result.rolling_daily_point.median_volume,3.0000145)

    def test_saved_journal_probe_synthetic_one_pass_and_lookup_once(self):
        baseline=full_day_history_baseline()
        lookup=Mock(side_effect=lambda symbol,day:baseline if symbol=="AAA" else None)
        t=at(10,0)
        events=[self.membership(),
                self.event(t,{"AAA":sample(t,1000),"BBB":sample(t,1000)}),
                self.event(t+timedelta(seconds=60),{"AAA":sample(t+timedelta(seconds=60),1200)})]
        report=evaluate_events(iter(events),day=DAY,bounds=(OPEN,at(16,0)),lookup=lookup,
                              poll_seconds_by_run={},compare_symbols=("AAA","BBB"))
        self.assertEqual(report["result"],"PASS")
        self.assertEqual(report["mismatches"],0)
        self.assertEqual(report["quote_observations"],3)
        self.assertEqual(report["history_lookups"],2)
        self.assertEqual(lookup.call_count,2)
        self.assertTrue(report["normalized_numeric_parity_demonstrated"])
        self.assertFalse(report["history_writes"])


if __name__=="__main__":
    unittest.main()
