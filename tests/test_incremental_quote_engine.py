"""Incremental state versus the existing full-prefix quote calculations."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, INITIAL_TARGETS, RAW_TARGET, NORMALIZED_TARGET, PRICE_TARGETS,
)
from mb_market_data.observation_overlay import MembershipBand, ObservationOverlayProjector
from mb_market_data.price_range_indicators import build_price_range_snapshot
from mb_market_data.quote_volume_indicators import build_quote_counter_snapshot, ROLLING_SECONDS_OPTIONS
from mb_market_data.quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import StoredAcquisition, StoredQuoteObservation
from mb_market_data.sampling_membership import SamplingHierarchyRevision
from test_volume_indicators import DAY, at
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
