"""No-network tests of explicit historical acquisition and reuse gates."""
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from acquire_historical_overlay_ohlcv import run, completed_reader
from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader
import test_overlay_historical_evidence as fixture
import test_overlay_historical_discovery as discovery

DAY=fixture.DAY
et=fixture.et
candle=fixture.candle


class HistoricalAcquisitionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.data=root/"data"
        self.evidence=root/"evidence"
        self.evidence.mkdir()
        self.reader=HistoricalEvidenceReader(self.evidence,session_date=DAY,
            opens=et(9,30),closes=et(16,0),market_data_root=self.data)
        self.client=Mock()
        self.factory=Mock(return_value=self.client)
        self.clock=lambda:et(17,0)
        self.folder=self.evidence/f"{DAY}-TEST"/"minute"

    def execute(self,fetch=False):
        return run(self.reader,"TEST",market_data_root=self.data,fetch=fetch,
                   client_factory=self.factory,clock=self.clock)

    def response(self,rows,symbol="TEST",code=200):
        raw=json.dumps({"symbol":symbol,"candles":rows},indent=1).encode()
        self.client.price_history.return_value=Mock(ok=code==200,status_code=code,content=raw)
        return raw

    def test_plan_only_without_client_or_writes(self):
        result=self.execute()
        self.assertEqual(result["status"],"PLAN_ONLY")
        self.assertTrue(result["request_needed"])
        self.factory.assert_not_called()
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.data.exists())

    def test_single_request_exact_raw_and_readback_then_no_duplicate(self):
        raw=self.response([candle(et(9,30),10,11,9,10,100),
                           candle(et(9,31),10,12,10,12,200)])
        result=self.execute(True)
        self.assertEqual(result["status"],"SAVED")
        self.assertEqual(result["application_price_history_attempts"],1)
        self.assertEqual(result["retained_minute_bars"],2)
        self.assertEqual(result["five_minute_candles_after"],1)
        self.assertEqual((self.folder/"price_history_raw.json").read_bytes(),raw)
        self.client.price_history.assert_called_once_with("TEST",frequencyType="minute",
            frequency=1,periodType="day",startDate=et(0,0),endDate=et(16,0),
            needExtendedHoursData=True,needPreviousClose=False)
        self.assertEqual(self.reader.for_symbol("TEST").cache.candles[0].volume,300)
        self.client.close.assert_called_once()
        self.assertEqual(self.execute(True)["status"],"REUSE_EXISTING")
        self.factory.assert_called_once()
        self.client.price_history.assert_called_once()

    def test_complete_native_source_prevents_authentication(self):
        discovery.shared(self.data,[candle(et(9,30),10,10,10,10,100)])
        result=self.execute(True)
        self.assertEqual(result["status"],"REUSE_EXISTING")
        self.assertEqual(result["source_before"],"shared_native_5m")
        self.factory.assert_not_called()

    def test_partial_live_source_can_be_completed(self):
        live=self.data/"live"
        discovery.live(live,et(10,7),[candle(et(9,30),10,10,10,10,111)])
        self.reader=HistoricalEvidenceReader(self.evidence,session_date=DAY,
            opens=et(9,30),closes=et(16,0),market_data_root=self.data,live_ohlcv_root=live)
        self.response([candle(et(9,30),12,12,12,12,123)])
        result=self.execute(True)
        self.assertEqual(result["coverage_before"],"partial_request")
        self.assertEqual(result["status"],"SAVED")
        self.assertEqual(result["source_after"],"historical_1m")

    def test_empty_valid_response_retained_and_not_repeated(self):
        self.response([])
        result=self.execute(True)
        self.assertEqual(result["status"],"SAVED")
        self.assertEqual(result["coverage_after"],"empty_response")
        self.assertEqual(self.execute(True)["status"],"REUSE_EXISTING")
        self.client.price_history.assert_called_once()

    def test_http_failure_and_wrong_symbol_never_publish(self):
        self.response([],code=429)
        result=self.execute(True)
        self.assertEqual(result["status"],"HTTP_ERROR")
        self.assertEqual(result["http_status"],429)
        self.assertFalse(self.folder.exists())
        self.response([],symbol="OTHER")
        result=self.execute(True)
        self.assertEqual(result["status"],"ACQUISITION_ERROR")
        self.assertEqual(result["application_price_history_attempts"],1)
        self.assertFalse(self.folder.exists())

    def test_corrupt_retained_bundle_blocks_fetch_before_auth(self):
        folder=fixture.minute_bundle(self.evidence,"TEST",[])
        (folder/"price_history_raw.json").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError,"SHA-256"):self.execute(True)
        self.factory.assert_not_called()

    def test_active_session_and_unsafe_destination_block_fetch(self):
        self.clock=lambda:et(15,0)
        with self.assertRaisesRegex(ValueError,"completed"):self.execute(True)
        self.clock=lambda:et(17,0)
        self.data=self.evidence/"nested-data"
        with self.assertRaisesRegex(ValueError,"outside"):self.execute(True)
        self.factory.assert_not_called()

    def test_saved_session_gate_requires_finished_controller(self):
        with patch("acquire_historical_overlay_ohlcv.inspect_session") as matched:
            matched.return_value.controller_phase_saved="COLLECTING"
            with self.assertRaisesRegex(ValueError,"completed saved"):
                completed_reader(self.data,self.evidence,DAY)
        self.factory.assert_not_called()
