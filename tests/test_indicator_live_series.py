"""Offline source-tail, live transactions, recovery and causal reference tests."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from mb_market_data.incremental_quote_engine import RAW_TARGET, NORMALIZED_TARGET, INITIAL_TARGETS
from mb_market_data.indicator_live_series import (
    LiveIndicatorSeries, LiveIndicatorReader, live_configuration, reference_update,
)
from mb_market_data.indicator_live_source import CommittedIndicatorSource, CommittedBatch, LiveSourceChanged, event_identity
from mb_market_data.quote_journal_replay import QuoteAcquisitionEvent, MembershipRevisionEvent
from mb_market_data.quote_observation_store import QuoteObservationStore, PollRunProvenance
from mb_market_data.watchlist_polling import WatchlistKind
import test_incremental_quote_engine as fixtures
from test_indicator_dashboard import full_day_history_baseline
from test_volume_indicators import DAY, at
import test_quote_journal_replay as journal_fixtures

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from run_live_indicator_series import ReferenceRefresh, pilot
from mb_market_data.observation_overlay import sha256_file


def no_updates(event,affected):
    return ()


class TestLiveIndicatorTransactions(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/"live.sqlite3"
        f=fixtures.TestIncrementalQuoteEngine()
        f.setUp()
        self.t=at(10,0)
        self.u=self.t+timedelta(seconds=60)
        self.events=(f.membership(),
            f.event(self.t,{"AAA":fixtures.sample(self.t,1000),"BBB":fixtures.sample(self.t,900)}),
            f.event(self.u,{"AAA":fixtures.sample(self.u,1200)}))
        self.baseline=full_day_history_baseline()
        self.config=live_configuration(session_date=DAY,session_open=at(9,30),session_close=at(16,0),
            rolling_seconds=60,source_identity={"fixture":"fixed"},implementation_identity={"test":"v1"})

    def owner(self,resume=False):
        return LiveIndicatorSeries(self.path,config=self.config,resume=resume)

    def test_concurrent_reader_sees_only_previous_committed_batch(self):
        with self.owner() as live:
            live.append_batch(self.events[:1],observed_at=self.t,choose_updates=no_updates)
            reader=LiveIndicatorReader(self.path)
            self.assertEqual(reader.summary()["events"],1)
            seen=[]
            def observe(event,affected):
                seen.append(reader.summary()["events"])
                return ()
            live.append_batch(self.events[1:],observed_at=self.u,choose_updates=observe)
            self.assertEqual(seen,[1,1])
            self.assertEqual(reader.summary()["events"],3)
            self.assertEqual(reader.summary()["points"],25)
            points=list(reader.iter_series("AAA",RAW_TARGET,start=self.u,end=self.u))
            self.assertEqual(len(points),1)
            self.assertEqual(points[0].result.value,200)
            self.assertEqual(points[0].event_id,self.events[-1].event_id)

    def test_resume_reconstructs_recorded_reference_not_current_catalog(self):
        update=reference_update("AAA",self.baseline,None,self.t)
        def choose(event,affected):
            return (update,) if event==self.events[1] else ()
        with self.owner() as live:
            live.append_batch(self.events[:2],observed_at=self.t,choose_updates=choose)
        with self.owner(resume=True) as live:
            self.assertFalse(live.recovered)
            with self.assertRaisesRegex(ValueError,"Recover complete"):
                live.append_batch(self.events[2:],observed_at=self.u,choose_updates=no_updates)
            for event in self.events[:2]:
                live.recover_event(event)
            self.assertTrue(live.recovered)
            live.append_batch(self.events[2:],observed_at=self.u,choose_updates=no_updates)
            self.assertEqual(live.point_count,25)
        reader=LiveIndicatorReader(self.path)
        points=list(reader.iter_series("AAA",NORMALIZED_TARGET))
        self.assertEqual(len(points),3)
        self.assertEqual(points[-1].result.value,.02)

    def test_failure_rolls_back_entire_batch_and_resume_replays_without_duplicates(self):
        with self.owner() as live:
            live.append_batch(self.events[:1],observed_at=self.t,choose_updates=no_updates)
            def fail(event,affected):
                if event==self.events[2]:
                    raise RuntimeError("injected after first event in batch")
                return ()
            with self.assertRaisesRegex(RuntimeError,"injected"):
                live.append_batch(self.events[1:],observed_at=self.u,choose_updates=fail)
            self.assertTrue(live.failed)
            self.assertEqual(LiveIndicatorReader(self.path).summary()["events"],1)
        with self.owner(resume=True) as live:
            live.recover_event(self.events[0])
            live.append_batch(self.events[1:],observed_at=self.u,choose_updates=no_updates)
            self.assertEqual(len(live.prefix),3)
            self.assertEqual(live.point_count,25)

    def test_recovery_detects_tampered_result(self):
        with self.owner() as live:
            live.append_batch(self.events,observed_at=self.u,choose_updates=no_updates)
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE points SET value=99999 WHERE event_no=3 AND series_id="
                    "(SELECT series_id FROM series WHERE symbol='AAA' AND definition_id=?)",(RAW_TARGET,))
        with self.owner(resume=True) as live:
            live.recover_event(self.events[0])
            live.recover_event(self.events[1])
            with self.assertRaisesRegex(ValueError,"differ from committed"):
                live.recover_event(self.events[2])

    def test_reference_observed_in_future_refused(self):
        update=reference_update("AAA",self.baseline,None,self.u)
        with self.owner() as live:
            live.append_batch(self.events[:1],observed_at=self.t,choose_updates=no_updates)
            with self.assertRaisesRegex(ValueError,"not causal"):
                live.append_batch(self.events[1:2],observed_at=self.u,
                    choose_updates=lambda event,affected:(update,))
            self.assertEqual(LiveIndicatorReader(self.path).summary()["events"],1)

    def test_reference_refresh_never_backdates_catchup_and_replacement_persists(self):
        clock=[self.t+timedelta(seconds=1)]
        baseline=[self.baseline]
        refresh=ReferenceRefresh(lambda symbol,day:baseline[0] if symbol=="AAA" else None,
                                 clock=lambda:clock[0])
        with self.owner() as live:
            live.append_batch(self.events[:1],observed_at=self.t,choose_updates=no_updates)
            refresh.refresh(live)
            self.assertEqual(len(refresh.pending),1)
            live.append_batch(self.events[1:2],observed_at=clock[0],choose_updates=refresh.choose)
            self.assertEqual(len(refresh.pending),1)
            live.append_batch(self.events[2:],observed_at=self.u,choose_updates=refresh.choose)
            self.assertEqual(len(refresh.pending),0)
            self.assertEqual(live.engine.evaluate("AAA").results[NORMALIZED_TARGET].value,.02)
            baseline[0]=full_day_history_baseline(daily_median=20_000)
            clock[0]=self.u+timedelta(seconds=1)
            refresh.refresh(live)
            f=fixtures.TestIncrementalQuoteEngine()
            f.setUp()
            t=self.u+timedelta(seconds=60)
            next_event=f.event(t,{"AAA":fixtures.sample(t,1600)})
            # Fixture uses acquisition identities that must be distinct.
            # A later scheduled timestamp alone does not make an ID unique.
            a=replace(next_event.acquisition,acquisition_id="replacement-event")
            next_event=QuoteAcquisitionEvent(a,tuple(replace(o,acquisition_id=a.acquisition_id)
                                                    for o in next_event.observations))
            live.append_batch((next_event,),observed_at=t,choose_updates=refresh.choose)
            self.assertEqual(live.engine.evaluate("AAA").results[NORMALIZED_TARGET].value,.02)
        points=list(LiveIndicatorReader(self.path).iter_series("AAA",NORMALIZED_TARGET))
        self.assertEqual([p.result.value for p in points],[None,None,.02,.02])
        with self.owner(resume=True) as live:
            for event in (*self.events,next_event):
                live.recover_event(event)
            self.assertTrue(live.recovered)

    def test_reference_future_preparation_is_deferred(self):
        future=replace(self.baseline,prepared_at_utc=self.u+timedelta(seconds=1))
        refresh=ReferenceRefresh(lambda s,d:future if s=="AAA" else None,clock=lambda:self.t)
        with self.owner() as live:
            live.append_batch(self.events[:1],observed_at=self.t,choose_updates=no_updates)
            refresh.refresh(live)
            live.append_batch(self.events[1:],observed_at=self.u,choose_updates=refresh.choose)
            self.assertEqual(live.engine.evaluate("AAA").results[NORMALIZED_TARGET].status,"waiting")
            self.assertIn("AAA",refresh.pending)

    def test_source_identity_config_and_existing_file_never_overwritten(self):
        with self.owner():
            pass
        with self.assertRaises(FileExistsError):
            self.owner()
        other=dict(self.config,source_identity={"different":"journal"})
        with self.assertRaisesRegex(ValueError,"differs"):
            LiveIndicatorSeries(self.path,config=other,resume=True)
        self.assertEqual(LiveIndicatorReader(self.path).summary()["events"],0)

    def test_foreground_worker_loop_recovers_and_drains_committed_prefix(self):
        plan=self.path.with_name("plan.json")
        plan.write_text("{}",encoding="utf-8")
        status=self.path.with_name("status.json")
        end=at(16,2,1)
        events=self.events
        calls=[]
        class Source:
            def read(inner,*,cutoff,prefix,limit):
                calls.append(len(prefix))
                if len(calls)==1:
                    raise sqlite3.OperationalError("database is locked")
                self.assertEqual(list(prefix),[event_identity(e) for e in events[:len(prefix)]])
                return CommittedBatch(events[len(prefix):len(prefix)+limit],len(events),len(events),{})
        with self.owner() as live:
            live.append_batch(events[:2],observed_at=self.t,choose_updates=no_updates)
        with self.owner(resume=True) as live:
            refresh=ReferenceRefresh(lambda s,d:None,clock=lambda:end)
            result=pilot(live,Source(),refresh,plan_path=plan,plan_hash=sha256_file(plan),
                         status_path=status,clock=lambda:end,wait=lambda seconds:None)
            self.assertEqual(result,0)
            self.assertTrue(live.recovered)
            self.assertEqual(live.point_count,25)
        saved=json.loads(status.read_text(encoding="utf-8"))
        self.assertEqual(saved["phase"],"ENDED_AT_CUTOFF")
        self.assertEqual(saved["verified_events"],3)
        self.assertEqual(saved["verified_points"],25)
        self.assertEqual(calls,[0,0])
        self.assertEqual(LiveIndicatorReader(self.path).summary()["events"],3)

    def test_new_cadence_metadata_is_immutable(self):
        with self.owner() as live:
            live.engine.register_poll_cadence({"synthetic":(0,30)})
            live.engine.register_poll_cadence({"synthetic":(0,30),"new-run":(5,20,35,50)})
            with self.assertRaisesRegex(ValueError,"changed"):
                live.engine.register_poll_cadence({"synthetic":(0,20,40)})


class TestCommittedIndicatorSource(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/"raw.sqlite3"
        self.day=journal_fixtures.SESSION_DATE
        self.t=datetime(2026,9,9,13,30,tzinfo=timezone.utc)
        self.store=QuoteObservationStore(self.path,session_date=self.day,schema_version=2)
        self.store.initialize()
        self.run=PollRunProvenance("test-run",self.t-timedelta(minutes=1),"test",{"poll_seconds":[0,30]})
        self.store.record_run(self.run)
        self.r0=journal_fixtures.make_hierarchy_revision(effective_at=self.t)
        with patch("mb_market_data.quote_observation_store._utc_now",return_value=self.t-timedelta(seconds=1)):
            self.store.record_membership_revision(self.r0)
        self.source=CommittedIndicatorSource(self.path,session_date=self.day,opening_sha256=self.r0.content_sha256)

    def add(self,kind,scheduled,completed,symbols):
        request=journal_fixtures.make_request(kind,scheduled_at=scheduled,symbols=symbols)
        self.store.record_acquisition(self.run.run_id,request,
            journal_fixtures.make_result(request,response_received_at=completed),completed_at=completed)
        return request

    def test_read_bounded_coherent_prefix_and_future_revision_gate(self):
        early=self.source.read(cutoff=self.t-timedelta(seconds=1),prefix=())
        self.assertEqual(early.events,())
        self.assertEqual(early.committed_events,1)
        r1=journal_fixtures.make_hierarchy_revision(effective_at=self.t+timedelta(seconds=10),revision=1)
        with patch("mb_market_data.quote_observation_store._utc_now",return_value=self.t+timedelta(seconds=2)):
            self.store.record_membership_revision(r1)
        self.add(WatchlistKind.UNI,self.t,self.t+timedelta(seconds=1),self.r0.uni_symbols)
        first=self.source.read(cutoff=self.t+timedelta(seconds=5),prefix=(),limit=1)
        self.assertEqual(first.eligible_events,2)
        self.assertIsInstance(first.events[0],MembershipRevisionEvent)
        prefix=[event_identity(first.events[0])]
        second=self.source.read(cutoff=self.t+timedelta(seconds=5),prefix=prefix)
        self.assertEqual(len(second.events),1)
        self.assertEqual(len(second.events[0].observations),2)
        self.assertEqual(second.poll_seconds_by_run,{"test-run":(0,30)})
        prefix.append(event_identity(second.events[0]))
        later=self.source.read(cutoff=self.t+timedelta(seconds=11),prefix=prefix)
        self.assertEqual(later.events[0].revision.revision,1)
        self.assertEqual(later.eligible_events,3)

    def test_late_commit_behind_processed_prefix_refused(self):
        self.add(WatchlistKind.FOCUS,self.t+timedelta(seconds=5),
                 self.t+timedelta(seconds=6),self.r0.focus_symbols)
        before=self.source.read(cutoff=self.t+timedelta(seconds=20),prefix=())
        prefix=[event_identity(e) for e in before.events]
        self.add(WatchlistKind.UNI,self.t,self.t+timedelta(seconds=2),self.r0.uni_symbols)
        with self.assertRaisesRegex(LiveSourceChanged,"prefix changed"):
            self.source.read(cutoff=self.t+timedelta(seconds=21),prefix=prefix)

    def test_source_r0_mismatch_refused(self):
        wrong=CommittedIndicatorSource(self.path,session_date=self.day,opening_sha256="wrong")
        with self.assertRaisesRegex(LiveSourceChanged,"Opening hierarchy"):
            wrong.read(cutoff=self.t,prefix=())

    def test_clock_reversal_before_processed_prefix_refused(self):
        before=self.source.read(cutoff=self.t,prefix=())
        prefix=[event_identity(e) for e in before.events]
        with self.assertRaisesRegex(LiveSourceChanged,"prefix changed"):
            self.source.read(cutoff=self.t-timedelta(seconds=1),prefix=prefix)


if __name__=="__main__":
    unittest.main()
