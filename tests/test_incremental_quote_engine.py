"""Incremental state versus the existing full-prefix quote calculations."""
from dataclasses import replace
from datetime import timedelta
import unittest

from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, INITIAL_TARGETS, RAW_TARGET, PRICE_TARGETS,
)
from mb_market_data.observation_overlay import MembershipBand, ObservationOverlayProjector
from mb_market_data.price_range_indicators import build_price_range_snapshot
from mb_market_data.quote_volume_indicators import build_quote_counter_snapshot, ROLLING_SECONDS_OPTIONS
from mb_market_data.quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent
from mb_market_data.quote_observation_store import StoredAcquisition, StoredQuoteObservation
from mb_market_data.sampling_membership import SamplingHierarchyRevision
from test_volume_indicators import DAY, at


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


if __name__=="__main__":
    unittest.main()
