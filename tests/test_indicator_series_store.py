"""Offline derived-series storage, readback, generation identity and interruption tests."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock
from contextlib import closing

from mb_market_data.incremental_quote_engine import (
    IncrementalQuoteEngine, INITIAL_TARGETS, NORMALIZED_TARGET, RAW_TARGET, PRICE_TARGETS,
)
from mb_market_data.indicator_series_store import (
    configuration, IndicatorSeriesWriter, IndicatorSeriesReader, verify_generation,
)
import test_incremental_quote_engine as fixtures
from test_indicator_dashboard import full_day_history_baseline
from test_volume_indicators import DAY, at

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from persist_indicator_series import persist_events, sample_readback


class TestIndicatorSeriesStore(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        f=fixtures.TestIncrementalQuoteEngine()
        f.setUp()
        t=at(10,0)
        u=t+timedelta(seconds=60)
        self.events=(f.membership(),
            f.event(t,{"AAA":fixtures.sample(t,1000),"BBB":fixtures.sample(t,900)}),
            f.event(u,{"AAA":fixtures.sample(u,1200)}))
        self.baseline=full_day_history_baseline()
        self.bounds=(at(9,30),at(16,0))

    def config(self,seconds=60):
        return configuration(session_date=DAY,session_open=self.bounds[0],session_close=self.bounds[1],
            rolling_seconds=seconds,source_identity={"synthetic":"fixed"},implementation_identity={"fixture":"v1"})

    def engine(self,seconds=60):
        return IncrementalQuoteEngine(session_date=DAY,session_open=self.bounds[0],
                                      session_close=self.bounds[1],rolling_seconds=seconds)

    def lookup(self,symbol,day):
        return self.baseline if symbol=="AAA" else None

    def build(self,name,seconds=60):
        path=self.root/name
        lookup=Mock(side_effect=self.lookup)
        with IndicatorSeriesWriter(path,config=self.config(seconds),commit_points=10) as writer:
            report=persist_events(iter(self.events),engine=self.engine(seconds),writer=writer,lookup=lookup)
            summary=writer.finish()
        self.assertEqual(lookup.call_count,2)
        return path,summary,report

    def test_exact_readback_of_all_indicators_nulls_and_versions(self):
        path,summary,report=self.build("first.sqlite3")
        self.assertEqual(summary["events"],3)
        self.assertEqual(summary["evaluations"],5)
        self.assertEqual(summary["points"],25)
        self.assertEqual(summary["series"],10)
        self.assertEqual(report["history_lookups"],2)
        self.assertEqual(verify_generation(path),summary)
        reader=IndicatorSeriesReader(path)
        points=list(reader.iter_series("AAA",NORMALIZED_TARGET))
        self.assertEqual(len(points),3)
        self.assertIsNone(points[0].result.value)
        self.assertEqual(points[0].result.status,"waiting")
        self.assertEqual(points[-1].result.value,.02)
        self.assertEqual(points[-1].result.definition_version,2)
        self.assertEqual(points[-1].result.unit,"fraction")
        self.assertEqual(points[-1].result.dependencies,(RAW_TARGET,))
        self.assertEqual(points[-1].result.through_utc,at(10,1))
        self.assertEqual(points[-1].evaluated_at_utc,at(10,1))
        self.assertEqual(points[-1].event_id,self.events[-1].event_id)
        self.assertEqual(points[-1].tier,"uni")
        raw=list(reader.iter_series("AAA",RAW_TARGET))
        self.assertEqual(raw[-1].result.value,200)
        self.assertIs(type(raw[-1].result.value),int)
        ranges=list(reader.iter_series("AAA",PRICE_TARGETS[0]))
        self.assertEqual(ranges[-1].result.value,30)
        self.assertIs(type(ranges[-1].result.value),float)
        self.assertEqual(sample_readback(path,["AAA"])["AAA"][RAW_TARGET]["points"],3)

    def test_inclusive_time_range_and_missing_series(self):
        path,_,_=self.build("ranges.sqlite3")
        reader=IndicatorSeriesReader(path)
        points=list(reader.iter_series("AAA",RAW_TARGET,start=at(10,0),end=at(10,0)))
        self.assertEqual(len(points),1)
        self.assertEqual(points[0].evaluated_at_utc,at(10,0))
        self.assertEqual(list(reader.iter_series("AAA",RAW_TARGET,start=at(12,0))),[])
        self.assertEqual(list(reader.iter_series("NONE",RAW_TARGET)),[])

    def test_independent_rebuild_has_same_logical_hash_parameter_change_does_not(self):
        _,first,_=self.build("a.sqlite3")
        _,again,_=self.build("b.sqlite3")
        _,other,_=self.build("c.sqlite3",seconds=30)
        self.assertEqual(first,again)
        self.assertNotEqual(first["generation_sha256"],other["generation_sha256"])

    def test_existing_output_is_never_overwritten(self):
        path=self.root/"existing.sqlite3"
        path.write_bytes(b"existing source evidence")
        with self.assertRaises(FileExistsError):
            IndicatorSeriesWriter(path,config=self.config())
        self.assertEqual(path.read_bytes(),b"existing source evidence")

    def test_interrupted_generation_is_not_visible_and_rebuild_is_independent(self):
        path=self.root/"interrupted.sqlite3"
        with IndicatorSeriesWriter(path,config=self.config(),commit_points=1) as writer:
            persist_events(iter(self.events[:1]),engine=self.engine(),writer=writer,lookup=self.lookup)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            IndicatorSeriesReader(path)
        with self.assertRaises(FileExistsError):
            IndicatorSeriesWriter(path,config=self.config())
        new,summary,_=self.build("replacement.sqlite3")
        self.assertEqual(verify_generation(new),summary)

    def test_corrupted_point_detected_by_full_generation_verification(self):
        path,_,_=self.build("changed.sqlite3")
        with closing(sqlite3.connect(path)) as c:
            with c:
                c.execute("UPDATE points SET value=123456 WHERE series_id=(SELECT series_id FROM series "
                          "WHERE symbol='AAA' AND definition_id=?) AND event_no=3",(RAW_TARGET,))
        with self.assertRaisesRegex(ValueError,"Stored indicator series differs"):
            verify_generation(path)

    def test_missing_or_duplicate_quote_evaluation_fails_generation(self):
        path=self.root/"incomplete.sqlite3"
        engine=self.engine()
        with IndicatorSeriesWriter(path,config=self.config()) as writer:
            persist_events(iter(self.events[:1]),engine=engine,writer=writer,lookup=self.lookup)
            event=self.events[1]
            engine.apply(event)
            with self.assertRaisesRegex(ValueError,"every affected"):
                writer.append(event,(engine.evaluate("AAA"),))
            with self.assertRaises(ValueError):
                writer.finish()
        with self.assertRaises(ValueError):
            IndicatorSeriesReader(path)

    def test_reference_change_requires_separate_generation(self):
        path=self.root/"refchange.sqlite3"
        engine=self.engine()
        with IndicatorSeriesWriter(path,config=self.config()) as writer:
            persist_events(iter(self.events[:1]),engine=engine,writer=writer,lookup=self.lookup)
            event=self.events[1]
            affected=engine.apply(event)
            engine.update_history_reference("AAA",full_day_history_baseline(daily_median=20_000))
            with self.assertRaisesRegex(ValueError,"Historical reference changed"):
                writer.append(event,(engine.evaluate(s) for s in affected))
        with self.assertRaises(ValueError):
            IndicatorSeriesReader(path)

    def test_configuration_and_rolling_parameter_mismatch_refused(self):
        path=self.root/"wrongwindow.sqlite3"
        engine=self.engine(seconds=30)
        affected=engine.apply(self.events[0])
        with IndicatorSeriesWriter(path,config=self.config(seconds=60)) as writer:
            with self.assertRaisesRegex(ValueError,"rolling-window parameter"):
                writer.append(self.events[0],(engine.evaluate(s) for s in affected))
        bad=self.config()
        bad["targets"][0]["version"]=99
        with self.assertRaises(ValueError):
            IndicatorSeriesWriter(self.root/"wrongdefinition.sqlite3",config=bad)

    def test_membership_evaluation_coverage_must_be_complete(self):
        path=self.root/"membership-gap.sqlite3"
        engine=self.engine()
        engine.apply(self.events[0])
        with IndicatorSeriesWriter(path,config=self.config()) as writer:
            with self.assertRaisesRegex(ValueError,"every changed-symbol"):
                writer.append(self.events[0],(engine.evaluate("AAA"),))
            with self.assertRaises(ValueError):
                writer.finish()

    def test_duplicate_event_refused_and_does_not_overwrite(self):
        path=self.root/"duplicate.sqlite3"
        engine=self.engine()
        with IndicatorSeriesWriter(path,config=self.config()) as writer:
            persist_events(iter(self.events[:1]),engine=engine,writer=writer,lookup=self.lookup)
            with self.assertRaisesRegex(ValueError,"Duplicate or out-of-order"):
                writer.append(self.events[0],(engine.evaluate(s) for s in engine.active_symbols))
            with self.assertRaises(ValueError):
                writer.finish()


if __name__=="__main__":
    unittest.main()
