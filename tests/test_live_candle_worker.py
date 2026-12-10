"""Offline merge, local-source refresh and foreground loop qualification."""
from contextlib import closing,redirect_stdout
from dataclasses import replace
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

from mb_market_data.indicator_live_candle_series import (
    LiveCandleSeries,LiveCandleSeriesReader,CandleInputObservation,live_candle_configuration,
)
from mb_market_data.indicator_live_source import CommittedBatch,event_identity
from mb_market_data.incremental_quote_engine import REGULAR_VOLUME_TARGET,RELATIVE_VOLUME_TARGET
from mb_market_data.observation_overlay import sha256_file
import test_incremental_quote_engine as fixtures
from test_indicator_dashboard import history_baseline
from test_volume_indicators import DAY,at,bar,overlay

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import run_live_candle_indicator_series as worker


class Clock:
    def __init__(self,instant):
        self.instant=instant
    def __call__(self):
        return self.instant
    def wait(self,seconds):
        self.instant+=timedelta(seconds=seconds)


class TestLiveCandleWorker(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/"live.sqlite3"
        self.plan=self.root/"plan.json"
        self.plan.write_text("{}",encoding="utf-8")
        self.status=self.root/"status.json"
        self.f=fixtures.TestIncrementalQuoteEngine()
        self.f.setUp()
        self.config=live_candle_configuration(session_date=DAY,session_open=at(9,30),
            session_close=at(13,0),symbols=("AAA","BBB"),source_identity={"fixture":"fixed"},
            implementation_identity={"fixture":"v1"})
        self.opening=self.f.membership()
        self.cache=overlay([bar(9,25,200,symbol="AAA"),bar(9,30,100,symbol="AAA")],
            symbol="AAA",received=at(9,35,5),requested_until=at(9,35),quotes=()).cache

    def owner(self):
        return LiveCandleSeries(self.path,config=self.config)

    def batch(self,events,eligible=None,committed=None):
        return CommittedBatch(tuple(events),len(events) if eligible is None else eligible,
            (len(events) if eligible is None else eligible) if committed is None else committed,{})

    def test_truncated_batch_defers_equal_time_inputs_and_boundary(self):
        t=at(9,35)
        q1=self.f.event(t,{"AAA":fixtures.sample(t)})
        q2=self.f.event(t,{"BBB":fixtures.sample(t)})
        pending=[CandleInputObservation("AAA","history",t,baseline=history_baseline("AAA"))]
        with self.owner() as series:
            self.assertFalse(worker.publish_eligible(series,self.batch((self.opening,q1),3),
                pending,cutoff=at(9,36),clock=lambda:at(9,36)))
            self.assertEqual(series.next_boundary,t)
            self.assertEqual(len(pending),1)
            self.assertTrue(worker.publish_eligible(series,self.batch((q2,),3),
                pending,cutoff=at(9,36),clock=lambda:at(9,36)))
            self.assertEqual(pending,[])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT kind FROM events ORDER BY event_no")],
                ["membership","quote","quote","input","boundary"])

    def test_inconsistent_source_batch_cannot_publish_boundary(self):
        with self.owner() as series:
            with self.assertRaisesRegex(ValueError,"Inconsistent bounded"):
                worker.publish_eligible(series,self.batch((),1),[],cutoff=at(9,36),clock=lambda:at(9,36))
        self.assertEqual(LiveCandleSeriesReader(self.path).summary()["events"],0)

    def test_late_commit_after_drained_boundary_stops_instead_of_backdating(self):
        with self.owner() as series:
            worker.publish_eligible(series,self.batch((self.opening,)),[],cutoff=at(9,36),clock=lambda:at(9,36))
            late=self.f.event(at(9,34),{"AAA":fixtures.sample(at(9,34))})
            with self.assertRaisesRegex(ValueError,"causal order"):
                worker.publish_eligible(series,self.batch((late,),2),[],cutoff=at(9,37),clock=lambda:at(9,37))
        summary=LiveCandleSeriesReader(self.path).summary()
        self.assertEqual(summary["journal_events"],1)
        self.assertEqual(summary["boundary_events"],1)

    def test_refresh_records_actual_read_completion_and_suppresses_same_payload(self):
        clock=Clock(at(9,36))
        cache_reader=Mock()
        def candle(symbol,**kwargs):
            clock.wait(1)
            return self.cache if symbol=="AAA" else None
        cache_reader.latest.side_effect=candle
        def history(symbol,day):
            clock.wait(1)
            return history_baseline(symbol)
        refresh=worker.LocalInputRefresh(cache_reader,history,clock=clock)
        with self.owner() as series:
            series.append_batch((self.opening,),observed_at=at(9,30))
            refresh.refresh(series)
            self.assertEqual([(i.symbol,i.kind,i.observed_at) for i in refresh.pending],
                [("AAA","candle",at(9,36,1)),("BBB","candle",at(9,36,2)),
                 ("AAA","history",at(9,36,3))])
            clock.wait(2)
            refresh.refresh(series)
            self.assertEqual(len(refresh.pending),3)
            self.assertEqual(refresh.candle_reads,4)
            self.assertEqual(refresh.history_reads,1)
            # A new read failure explicitly invalidates previously valid input.
            cache_reader.latest.side_effect=ValueError("bad saved bundle")
            clock.wait(2)
            refresh.refresh(series)
            self.assertEqual(len(refresh.pending),5)
            self.assertEqual(refresh.pending[-2].error,"ValueError: bad saved bundle")
            self.assertIsNone(refresh.pending[-2].cache)

    def test_history_rotation_and_future_preparation_gate(self):
        clock=Clock(at(9,36))
        cache_reader=Mock()
        cache_reader.latest.return_value=None
        calls=[]
        def history(symbol,day):
            calls.append(symbol)
            baseline=history_baseline(symbol)
            return replace(baseline,prepared_at_utc=at(9,50)) if len(calls)==1 else baseline
        refresh=worker.LocalInputRefresh(cache_reader,history,clock=clock)
        with self.owner() as series:
            series.append_batch((self.opening,),observed_at=at(9,30))
            for _ in range(3):
                refresh.refresh(series)
                clock.wait(worker.HISTORY_SECONDS)
            self.assertEqual(calls,["AAA","BBB","AAA"])
            changes=[i for i in refresh.pending if i.kind=="history"]
            self.assertEqual(len(changes),3)
            self.assertIsNone(changes[0].baseline)
            self.assertIn("not-yet-visible",changes[0].error)
            self.assertIsNotNone(changes[-1].baseline)

    def test_delayed_live_input_and_clock_only_publication(self):
        q=self.f.event(at(9,31),{"AAA":fixtures.sample(at(9,31))})
        pending=[CandleInputObservation("AAA","candle",at(9,36),cache=self.cache),
                 CandleInputObservation("AAA","history",at(9,36),baseline=history_baseline("AAA"))]
        with self.owner() as series:
            worker.publish_eligible(series,self.batch((self.opening,q)),pending,
                cutoff=at(9,35,59),clock=lambda:at(9,36,9))
            self.assertEqual(len(pending),2)
            worker.publish_eligible(series,self.batch((),2),pending,
                cutoff=at(9,36),clock=lambda:at(9,36,10))
            self.assertEqual(len(pending),0)
            worker.publish_eligible(series,self.batch((),2),pending,
                cutoff=at(9,40),clock=lambda:at(9,40,10))
        reader=LiveCandleSeriesReader(self.path)
        self.assertIsNone(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,35,59)).result.value)
        self.assertEqual(reader.as_of("AAA",RELATIVE_VOLUME_TARGET,at(9,36)).result.value,2)
        self.assertEqual(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,40)).result.status,"partial")
        self.assertEqual(reader.summary()["boundary_events"],2)

    def test_foreground_loop_retries_busy_and_drains_close_without_input_backfill(self):
        # Begin near close with a delayed prefix. Return small source batches
        # despite the requested upper bound, and expose a source BUSY first.
        events=(self.opening,self.f.event(at(12,59),{"AAA":fixtures.sample(at(12,59))}))
        clock=Clock(at(13,1,58))
        calls=[]
        class Source:
            def read(_,*,cutoff,prefix,limit):
                calls.append(len(prefix))
                if len(calls)==1:
                    raise sqlite3.OperationalError("database is locked")
                self.assertEqual(list(prefix),[event_identity(e) for e in events[:len(prefix)]])
                return self.batch(events[len(prefix):len(prefix)+1],len(events))
        refresh=worker.LocalInputRefresh(Mock(),Mock(),clock=clock)
        with self.owner() as series:
            result=worker.pilot(series,Source(),refresh,plan_path=self.plan,
                plan_hash=sha256_file(self.plan),status_path=self.status,
                clock=clock,wait=clock.wait)
            self.assertEqual(result,0)
        saved=json.loads(self.status.read_text(encoding="utf-8"))
        self.assertEqual(saved["phase"],"ENDED_AT_CUTOFF")
        self.assertEqual(saved["journal_events"],2)
        self.assertEqual(saved["boundary_events"],42)
        self.assertEqual(saved["source_busy_retries"],1)
        self.assertEqual(saved["source_backlog"],0)
        self.assertEqual(saved["input_events"],0)
        self.assertEqual(calls,[0,0,1])
        self.assertEqual(refresh.candle_reads,0)

    def test_plan_only_and_inspect_do_not_start_worker_or_create_outputs(self):
        data=self.root/"production-data"
        plan={"data_root":str(data),"overlay_ohlcv_enabled":True,
              "overlay_ohlcv_evidence_root":str(data/"output"/"overlay_ohlcv_live"),
              "opening_content_sha256":"opening-fixture"}
        with patch.object(worker,"ROOT",self.root),patch.object(worker,"paths_for",
                return_value=(self.root/"qa"/"pilot.sqlite3",self.root/"qa"/"status.json")),patch.object(
                worker,"load_plan",return_value=(self.plan,plan,DAY,self.root/"journal.sqlite3",
                (at(9,30),at(13,0)),Mock())),patch.object(worker,"candle_identity",return_value={"fixture":"v1"}),patch.object(
                worker,"pilot",side_effect=AssertionError("unexpected worker")),redirect_stdout(StringIO()) as out:
            result=worker.main(["--plan-file",str(self.plan),"--symbols","AAA","BBB"])
        self.assertEqual(result,0)
        self.assertEqual(json.loads(out.getvalue())["result"],"PLAN_ONLY")
        self.assertFalse((self.root/"qa").exists())
        with self.owner() as series:
            series.append_batch((self.opening,),observed_at=at(9,30))
        with redirect_stdout(StringIO()) as out:
            result=worker.main(["--inspect-db",str(self.path),"--symbols","AAA"])
        self.assertEqual(result,0)
        self.assertEqual(json.loads(out.getvalue())["committed"]["journal_events"],1)


if __name__=="__main__":
    unittest.main()
