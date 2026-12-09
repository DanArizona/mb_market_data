"""Synthetic qualification of the live candle publication and transaction layer."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mb_market_data.indicator_candle_series import CandleSeriesReader
from mb_market_data.indicator_live_candle_series import (
    LiveCandleSeries,LiveCandleSeriesReader,CandleInputObservation,CandleBoundary,
    live_candle_configuration,
)
from mb_market_data.incremental_quote_engine import (
    REGULAR_VOLUME_TARGET,REGULAR_TURNOVER_TARGET,OVERNIGHT_TURNOVER_TARGET,
    RELATIVE_VOLUME_TARGET,
)
import test_incremental_quote_engine as fixtures
from test_indicator_dashboard import history_baseline
from test_volume_indicators import DAY,at,bar,overlay


class TestLiveCandleSeries(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"live-candle.sqlite3"
        self.f = fixtures.TestIncrementalQuoteEngine()
        self.f.setUp()
        self.config = live_candle_configuration(session_date=DAY,
            session_open=at(9,30),session_close=at(13,0),symbols=("AAA",),
            source_identity={"fixture":"fixed"},implementation_identity={"fixture":"v1"})
        self.opening = self.f.membership()
        self.quote = self.f.event(at(9,31),{"AAA":fixtures.sample(at(9,31))})
        self.boundary = CandleBoundary(at(9,35))
        self.cache = overlay([
            bar(9,25,200,symbol="AAA"),bar(9,30,100,symbol="AAA"),
        ],symbol="AAA",received=at(9,35,5),requested_until=at(9,35),quotes=()).cache
        self.candle = CandleInputObservation("AAA","candle",at(9,35,7),cache=self.cache)
        self.history = CandleInputObservation("AAA","history",at(9,35,8),
                                              baseline=history_baseline("AAA"))

    def writer(self):
        return LiveCandleSeries(self.path,config=self.config)

    def prepare(self,writer):
        writer.append_batch((self.opening,self.quote,self.boundary),observed_at=at(9,35,10))

    def test_actual_input_observation_not_provider_receipt_or_preparation(self):
        with self.writer() as writer:
            self.prepare(writer)
            writer.append_batch((self.candle,self.history),observed_at=at(9,35,11))
        reader=LiveCandleSeriesReader(self.path)
        for t in (at(9,34),at(9,35,5),at(9,35,6)):
            self.assertIsNone(reader.as_of("AAA",REGULAR_VOLUME_TARGET,t).result.value)
        self.assertEqual(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,35,7)).result.value,100)
        self.assertEqual(reader.as_of("AAA",OVERNIGHT_TURNOVER_TARGET,at(9,35,7)).result.value,20)
        self.assertIsNone(reader.as_of("AAA",RELATIVE_VOLUME_TARGET,at(9,35,7)).result.value)
        point=reader.as_of("AAA",RELATIVE_VOLUME_TARGET,at(9,35,8))
        self.assertEqual(point.result.value,2)
        self.assertEqual(point.evaluated_at_utc,at(9,35,8))
        self.assertEqual(point.result.through_utc,at(9,35))
        self.assertIsNone(reader.as_of("BBB",REGULAR_VOLUME_TARGET,at(9,35,8)))
        with closing(sqlite3.connect(self.path)) as db:
            payload=json.loads(db.execute("SELECT input_payload FROM events WHERE event_no=4").fetchone()[0])
            self.assertEqual(payload["cache"]["source_payload_sha256"],self.cache.source_payload_sha256)
            self.assertIsNotNone(payload["observed_us"])

    def test_equal_share_confirmation_suppressed_changed_share_and_boundary_retained(self):
        with self.writer() as writer:
            self.prepare(writer)
            writer.append_batch((self.candle,self.history),observed_at=at(9,35,11))
            t=at(9,36)
            self.assertEqual(writer.append_batch((self.f.event(t,{"AAA":fixtures.sample(t)}),),
                                                 observed_at=t),0)
            u=at(9,37)
            receipt,values,status=fixtures.sample(u)
            values["shares_outstanding"]=2000
            self.assertEqual(writer.append_batch((self.f.event(u,{"AAA":(receipt,values,status)}),),
                                                 observed_at=u),2)
            writer.append_batch((CandleBoundary(at(9,40)),),observed_at=at(9,40))
        reader=LiveCandleSeriesReader(self.path)
        self.assertEqual(reader.as_of("AAA",REGULAR_TURNOVER_TARGET,at(9,37)).result.value,5)
        point=reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,40))
        self.assertEqual(point.result.value,100)
        self.assertEqual(point.result.status,"partial")
        self.assertEqual(point.result.through_utc,at(9,35))
        self.assertGreater(reader.summary()["suppressed_points"],0)

    def test_source_replacement_and_explicit_invalidation(self):
        with self.writer() as writer:
            self.prepare(writer)
            writer.append_batch((self.candle,self.history),observed_at=at(9,35,11))
            revised=replace(self.cache,candles=(bar(9,25,300,symbol="AAA"),
                bar(9,30,150,symbol="AAA")),source_payload_sha256="b"*64,
                acquired_at_utc=at(9,36))
            update=CandleInputObservation("AAA","candle",at(9,36,2),cache=revised)
            writer.append_batch((update,),observed_at=at(9,36,3))
            invalid=CandleInputObservation("AAA","candle",at(9,37),error="invalid bundle")
            writer.append_batch((invalid,),observed_at=at(9,37))
        reader=LiveCandleSeriesReader(self.path)
        self.assertEqual(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,36,2)).result.value,150)
        self.assertEqual(reader.as_of("AAA",OVERNIGHT_TURNOVER_TARGET,at(9,36,2)).result.value,30)
        self.assertIsNone(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,37)).result.value)

    def test_future_receipt_or_preparation_refused(self):
        cases=(replace(self.candle,observed_at=at(9,35,4)),
               replace(self.history,baseline=replace(self.history.baseline,prepared_at_utc=at(9,36))))
        for index,update in enumerate(cases):
            with self.subTest(kind=update.kind):
                path=self.path.with_name(f"future-{index}.sqlite3")
                with LiveCandleSeries(path,config=self.config) as writer:
                    self.prepare(writer)
                    with self.assertRaisesRegex(ValueError,"Noncausal"):
                        writer.append_batch((update,),observed_at=at(9,36))
                self.assertEqual(LiveCandleSeriesReader(path).summary()["events"],3)

    def test_late_journal_event_cannot_cross_local_publication_frontier(self):
        with self.writer() as writer:
            self.prepare(writer)
            writer.append_batch((self.candle,),observed_at=at(9,35,11))
            t=at(9,35,6)
            with self.assertRaisesRegex(ValueError,"causal order"):
                writer.append_batch((self.f.event(t,{"AAA":fixtures.sample(t)}),),
                                     observed_at=at(9,36))
        self.assertEqual(LiveCandleSeriesReader(self.path).summary()["events"],4)

    def test_clock_boundary_order_and_no_skipped_boundary(self):
        with self.writer() as writer:
            writer.append_batch((self.opening,),observed_at=at(9,31))
            t=at(9,36)
            with self.assertRaisesRegex(ValueError,"Missing completed"):
                writer.append_batch((self.f.event(t,{"AAA":fixtures.sample(t)}),),observed_at=t)
        self.assertEqual(LiveCandleSeriesReader(self.path).summary()["events"],1)

    def test_readers_see_only_committed_batches_and_failure_rolls_back(self):
        with self.writer() as writer:
            self.prepare(writer)
            reader=LiveCandleSeriesReader(self.path)
            original=writer._append
            seen=[]
            def observe(item,stamp):
                original(item,stamp)
                seen.append(reader.summary()["events"])
                if item is self.history:
                    raise RuntimeError("injected failure")
            with patch.object(writer,"_append",side_effect=observe):
                with self.assertRaisesRegex(RuntimeError,"injected"):
                    writer.append_batch((self.candle,self.history),observed_at=at(9,35,11))
            self.assertEqual(seen,[3,3])
            self.assertTrue(writer.failed)
            self.assertEqual(reader.summary()["events"],3)
            self.assertIsNone(reader.as_of("AAA",REGULAR_VOLUME_TARGET,at(9,36)).result.value)
            with self.assertRaisesRegex(ValueError,"closed or failed"):
                writer.append_batch((self.candle,),observed_at=at(9,36))

    def test_existing_file_protected_and_offline_reader_refuses_live_format(self):
        with self.writer() as writer:
            self.prepare(writer)
        with self.assertRaises(FileExistsError):
            self.writer()
        with self.assertRaisesRegex(ValueError,"Not a supported candle"):
            CandleSeriesReader(self.path)
        self.assertEqual(LiveCandleSeriesReader(self.path).summary()["events"],3)


if __name__=="__main__":
    unittest.main()
