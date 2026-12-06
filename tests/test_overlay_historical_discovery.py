"""Offline reuse of retained native and one-minute chart evidence."""
from dataclasses import replace
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from mb_market_data.history_stats import HistoryStore, SessionSpec
from mb_market_data.observation_overlay import (
    ObservationOverlayProjector, HISTORICAL_REGULAR_CACHE_VERSION,
    HISTORICAL_REGULAR_SOURCE,
)
from mb_market_data.history_preparation import parse_historical_payload
from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader, SOURCE
from mb_market_data.overlay_live_ohlcv import (
    LiveOHLCVAcquisition, _build_closed_cache, publish_live_ohlcv,
)
from mb_market_data.observation_overlay_view import build_observation_overlay_figure
import test_overlay_historical_evidence as fixture
import test_observation_overlay_view as view_fixture

DAY=fixture.DAY
et=fixture.et
candle=fixture.candle


def shared(root, rows, symbol="TEST"):
    store=HistoryStore(root)
    session=SessionSpec(DAY,et(9,30),et(16,0))
    payload={"symbol":symbol,"candles":rows}
    raw=json.dumps(payload).encode()
    bars=parse_historical_payload(payload,symbol=symbol,sessions=(session,))
    sid=store.ingest(symbol=symbol,bars=bars,sessions=(session,),raw_payload=raw,
                     acquired_at_utc=et(17,0),request_metadata={"synthetic":True})
    return store,sid


def live(root, cutoff, rows, symbol="TEST"):
    payload={"symbol":symbol,"candles":rows}
    raw=json.dumps(payload).encode()
    received=cutoff+timedelta(seconds=1)
    cache,skipped=_build_closed_cache(payload,symbol=symbol,session_date=DAY,
        requested_until_et=cutoff,received_at_utc=received,raw_sha=hashlib.sha256(raw).hexdigest())
    return publish_live_ohlcv(root,LiveOHLCVAcquisition(cache,raw,cutoff,received,skipped,200))


class HistoricalDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.minute=self.root/"minute-experiment"
        self.minute.mkdir()
        self.data=self.root/"data"
        self.live=self.root/"live"

    def reader(self):
        return HistoricalEvidenceReader(self.minute,session_date=DAY,opens=et(9,30),
            closes=et(16,0),market_data_root=self.data,live_ohlcv_root=self.live)

    def test_shared_native_regular_session_is_exact_read_only_source(self):
        store,_=shared(self.data,[candle(et(9,30),10,11,9,10,123),
                                   candle(et(9,45),12,12,12,12,456)])
        before=store.database_path.read_bytes()
        evidence=self.reader().for_symbol("TEST")
        self.assertEqual(evidence.candle_source,"shared_native_5m")
        self.assertEqual(evidence.coverage_status,"regular_request_complete")
        self.assertEqual(evidence.cache.cache_version,HISTORICAL_REGULAR_CACHE_VERSION)
        self.assertEqual(evidence.cache.source,HISTORICAL_REGULAR_SOURCE)
        self.assertFalse(evidence.cache.extended_hours)
        self.assertEqual([b.volume for b in evidence.cache.candles],[123,456])
        self.assertEqual(evidence.cache.request_start_et,et(9,30))
        self.assertEqual(evidence.anchors,())
        self.assertIn("premarket not included",evidence.note)
        self.assertEqual(store.database_path.read_bytes(),before)
        self.assertIsNone(self.reader().for_symbol("OTHER").cache)

    def test_partial_live_cache_is_not_full_session(self):
        live(self.live,et(10,7),[candle(et(9,30),10,10,10,10,111),
                                 candle(et(10,5),20,20,20,20,222)])
        evidence=self.reader().for_symbol("TEST")
        self.assertEqual(evidence.candle_source,"saved_live_5m")
        self.assertEqual(evidence.coverage_status,"partial_request")
        self.assertEqual([b.volume for b in evidence.cache.candles],[111])
        self.assertIn("PARTIAL REQUEST",evidence.note)

    def test_shared_full_request_preferred_to_partial_live(self):
        shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        live(self.live,et(10,7),[candle(et(9,30),20,20,20,20,999)])
        evidence=self.reader().for_symbol("TEST")
        self.assertEqual(evidence.candle_source,"shared_native_5m")
        self.assertEqual(evidence.cache.candles[0].close,11)

    def test_full_live_request_includes_extended_hours_and_wins_over_shared(self):
        shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        live(self.live,et(16,0),[candle(et(9,25),9,9,9,9,100),
                                 candle(et(9,30),20,20,20,20,999)])
        evidence=self.reader().for_symbol("TEST")
        self.assertEqual(evidence.candle_source,"saved_live_5m")
        self.assertEqual(evidence.coverage_status,"regular_request_complete")
        self.assertEqual([b.close for b in evidence.cache.candles],[9,20])

    def test_one_minute_preferred_without_splicing_native_sources(self):
        shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        fixture.minute_bundle(self.minute,"TEST",[candle(et(10,1),22,22,22,22,10)])
        evidence=self.reader().for_symbol("TEST")
        self.assertEqual(evidence.candle_source,"historical_1m")
        self.assertEqual(evidence.cache.source,SOURCE)
        self.assertEqual([b.close for b in evidence.cache.candles],[22])

    def test_empty_is_not_missing_and_empty_minute_may_reuse_native(self):
        fixture.minute_bundle(self.minute,"TEST",[])
        empty=self.reader().for_symbol("TEST")
        missing=self.reader().for_symbol("OTHER")
        self.assertEqual(empty.coverage_status,"empty_response")
        self.assertEqual(missing.coverage_status,"unacquired")
        self.assertIsNone(missing.cache)
        self.assertFalse(self.data.exists())
        shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        fallback=self.reader().for_symbol("TEST")
        self.assertEqual(fallback.candle_source,"shared_native_5m")
        self.assertIn("one-minute response was empty",fallback.note)

    def test_corrupt_shared_source_is_not_silently_used(self):
        store,sid=shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        (store.provider_data_root/sid[:2]/sid/"response.json").write_text("{}",encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"hash check"):
            self.reader().for_symbol("TEST")

    def test_native_hover_provenance_and_live_update_guard(self):
        shared(self.data,[candle(et(9,30),11,11,11,11,123)])
        evidence=self.reader().for_symbol("TEST")
        value=replace(view_fixture.overlay(),cache=evidence.cache,candles=evidence.cache.candles,
                      historical_evidence_note=evidence.note)
        fig=build_observation_overlay_figure(value,detailed_hover=True,shift_hover=True)
        hover=" ".join(t.hovertemplate or "" for t in fig.data if t.name=="5-minute OHLC")
        self.assertIn("native regular-session",hover)
        self.assertNotIn("one-minute aggregation",hover)
        projector=ObservationOverlayProjector(cache=None,symbol="TEST",session_date=DAY)
        with self.assertRaisesRegex(ValueError,"cannot be installed as live"):
            projector.update_live_cache(evidence.cache)
