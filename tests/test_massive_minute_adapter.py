"""Synthetic Massive AM and REST adapter regression. No provider connection."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import unittest

from mb_market_data.massive_minute_adapter import (
    CertifiedCoverage, MASSIVE_CANDLE_BASIS, MinuteLedger, parse_rest_snapshot,
    parse_websocket_frame,
)
from mb_market_data.observation_overlay import ET

DAY = date(2026, 12, 10)


def at(hour, minute, second=0):
    return datetime(2026, 12, 10, hour, minute, second, tzinfo=ET)


def ms(t):
    return int(t.timestamp()*1000)


def frame(minute, dv="10.125001", *, symbol="MSFT", o=10, h=12, l=9, c=11):
    start=at(9,minute)
    return {"ev":"AM","sym":symbol,"s":ms(start),"e":ms(start+timedelta(minutes=1)),
            "o":o,"h":h,"l":l,"c":c,"v":10,"dv":dv,"av":999999}


def ws(rows, receipt=at(9,36)):
    return parse_websocket_frame(json.dumps(rows).encode(),received_at=receipt)


def rest(rows, receipt=at(9,37), **changes):
    payload={"ticker":"MSFT","status":"OK","adjusted":False,"resultsCount":len(rows),
             "results":rows,**changes}
    # Decimal input represented as numeric JSON rather than converting via float.
    raw=json.dumps(payload).replace('"0.250001"', '0.250001').encode()
    return parse_rest_snapshot(raw,symbol="MSFT",requested_start=at(9,30),
                               requested_end=at(9,35),received_at=receipt,limit=5000)


def row(minute, v):
    return {"t":ms(at(9,minute)),"o":10,"h":12,"l":9,"c":11,"v":v}


def coverage(end=at(9,35), certified=at(9,36)):
    return CertifiedCoverage("MSFT",DAY,at(9,30),end,certified,"a"*64)


class TestMassiveMinuteAdapter(unittest.TestCase):
    def test_ws_decimal_not_integer_or_accumulated_volume(self):
        raw=json.dumps([frame(30,"10.125001"),{"ev":"status","status":"success"}]).encode()
        batch=parse_websocket_frame(raw,received_at=at(9,31))
        self.assertEqual(batch.raw,raw)
        self.assertEqual(batch.bars[0].volume,Decimal("10.125001"))
        self.assertEqual(batch.bars[0].volume_micros,10125001)
        self.assertEqual(batch.bars[0].end_utc,at(9,31))
        self.assertEqual(len(batch.payload_sha256),64)

    def test_ws_rejects_missing_precision_invalid_times_and_prices(self):
        for changes in ({"dv":None},{"dv":"-0.5"},{"dv":"0.0000001"},{"dv":"NaN"},
                        {"e":ms(at(9,32))},{"s":ms(at(9,30,1))},{"h":8},{"ev":"A"}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                ws([{**frame(30),**changes}])
        with self.assertRaises(ValueError):
            ws([frame(35)],at(9,34))

    def test_rest_exact_numeric_and_empty_response(self):
        batch=rest([row(30,"0.250001")])
        self.assertEqual(batch.bars[0].volume,Decimal("0.250001"))
        self.assertEqual(rest([]).bars,())
        self.assertEqual(batch.rest_end_utc,at(9,35))

    def test_rest_refuses_partial_wrong_identity_and_duplicate_bars(self):
        for changes in ({"next_url":"https://example.invalid/page2"},{"ticker":"INTC"},
                        {"status":"ERROR"},{"adjusted":True},{"resultsCount":99}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                rest([row(30,10)],**changes)
        for rows in ([row(30,10),row(30,20)],[row(35,10)],[row(34,10),row(32,20)]):
            with self.assertRaises(ValueError):
                rest(rows)

    def test_rollup_uses_first_last_extrema_and_exact_sum(self):
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"0.125001",o=10,h=12,l=9,c=11),
                         frame(32,"10.25",o=11,h=15,l=8,c=12),
                         frame(34,"2.000001",o=12,h=13,l=10,c=13),
                         frame(32,"999",symbol="INTC")]))
        evidence=ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        self.assertEqual(len(ledger.minute_bars),3)
        self.assertEqual(len(evidence.bars),1)
        b=evidence.bars[0]
        self.assertEqual((b.open,b.high,b.low,b.close,b.volume),(10,15,8,13,Decimal("12.375002")))
        with self.assertRaisesRegex(ValueError,"Fractional indicator"):
            evidence.to_whole_share_input()

    def test_correction_is_replacement_and_manifest_changes(self):
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"10"),frame(31,"20")]))
        before=ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        ledger.apply(ws([frame(30,"7.25"),frame(30,"8.25")],at(9,37)))
        after=ledger.five_minute_evidence(coverage(),observed_at=at(9,37))
        self.assertEqual(before.bars[0].volume,Decimal(30))
        self.assertEqual(after.bars[0].volume,Decimal("28.25"))
        self.assertNotEqual(before.manifest,after.manifest)
        self.assertEqual(len(ledger.batches),2)
        with self.assertRaises(ValueError):
            ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        with self.assertRaises(ValueError):
            ledger.apply(ws([frame(32)],at(9,36)))

    def test_rest_replaces_complete_range_even_when_bar_disappears(self):
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"5"),frame(32,"6"),frame(35,"7")]))
        ledger.apply(rest([row(31,20)]))
        self.assertEqual([b.start_utc for b in ledger.minute_bars],[at(9,31),at(9,35)])
        evidence=ledger.five_minute_evidence(coverage(),observed_at=at(9,37))
        self.assertEqual(evidence.bars[0].volume,20)
        ledger.apply(rest([],receipt=at(9,38)))
        self.assertEqual(ledger.five_minute_evidence(coverage(),observed_at=at(9,38)).bars,())

    def test_coverage_required_and_no_provisional_tail_or_fabricated_bars(self):
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"1"),frame(35,"2")],at(9,35,30)))
        with self.assertRaises(ValueError):
            ledger.five_minute_evidence(None,observed_at=at(9,36))
        with self.assertRaises(ValueError):
            ledger.five_minute_evidence(coverage(),observed_at=at(9,35,59))
        evidence=ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        self.assertEqual(evidence.bars[0].volume,1)
        self.assertEqual(len(evidence.bars),1)
        with self.assertRaises(ValueError):
            coverage(end=at(9,40))
        with self.assertRaises(ValueError):
            coverage(end=at(9,34))

    def test_integral_bridge_is_lossless_and_receipt_qualified(self):
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"10.25"),frame(31,"9.75")]))
        evidence=ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        snapshot=evidence.to_whole_share_input()
        self.assertEqual(snapshot.basis,MASSIVE_CANDLE_BASIS)
        self.assertEqual(snapshot.candles[0].volume,20)
        self.assertEqual(snapshot.received_at_utc,at(9,36))
        self.assertEqual(snapshot.covered_end_utc,at(9,35))
        self.assertEqual(len(snapshot.source_payload_sha256),64)

    def test_native_fractional_input_bridge_keeps_all_microshares(self):
        from mb_market_data.indicator_candle_volume import CumulativeCandleVolume
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"10.125001"),frame(31,"0.000001")]))
        evidence=ledger.five_minute_evidence(coverage(),observed_at=at(9,36))
        snapshot=evidence.to_indicator_input()
        self.assertEqual(snapshot.candles[0].volume_micros,10_125_002)
        state=CumulativeCandleVolume.from_input(symbol="MSFT",session_date=DAY,
                    session_open=at(9,30),session_close=at(16,0),snapshot=snapshot)
        result=state.evaluate(at=at(9,36),live_mode=True)
        self.assertEqual(result.regular.value,10.125002)
        self.assertEqual(result.regular.status,"ready")
        self.assertIsNone(result.overnight.value)

    def test_mixed_whole_and_microshare_bars_and_missing_prefix(self):
        from dataclasses import replace
        from mb_market_data.observation_overlay import OverlayCandle
        from mb_market_data.indicator_candle_volume import CumulativeCandleVolume
        ledger=MinuteLedger("MSFT",DAY)
        ledger.apply(ws([frame(30,"0.000001")]))
        snapshot=ledger.five_minute_evidence(coverage(),observed_at=at(9,36)).to_indicator_input()
        mixed=replace(snapshot,covered_end_utc=at(9,40),received_at_utc=at(9,40,5),
                      candles=snapshot.candles+(OverlayCandle("MSFT",at(9,35),10,12,9,11,7),))
        state=CumulativeCandleVolume.from_input(symbol="MSFT",session_date=DAY,
                    session_open=at(9,30),session_close=at(16,0),snapshot=mixed)
        result=state.evaluate(at=at(9,40,5),live_mode=True)
        self.assertEqual(result.regular.value,7.000001)
        self.assertIsNone(result.overnight.value)
        self.assertIsNone(state.evaluate(at=at(9,40,4),live_mode=True).regular.value)
        with self.assertRaises(ValueError):
            replace(snapshot.candles[0],volume_micros=0.1)
        with self.assertRaises(ValueError):
            replace(snapshot.candles[0],volume_micros=True)

    def test_unrepresentable_fraction_is_unavailable_not_rounded(self):
        from mb_market_data.indicator_core import calculate_regular_session_volume, calculate_overnight_reported_volume
        from mb_market_data.reported_volume import publish_microshares, MICROSHARES_PER_SHARE
        exact=1_000_000_000_000_000_001
        self.assertIsNone(publish_microshares(exact))
        self.assertEqual(publish_microshares(1),0.000001)
        self.assertEqual(publish_microshares(7_000_000),7)
        result=calculate_regular_session_volume(exact,0,through_utc=at(9,35),
                                                volume_scale=MICROSHARES_PER_SHARE)
        self.assertEqual((result.status,result.value),("unavailable",None))
        self.assertIn("precision",result.reason)
        result=calculate_overnight_reported_volume(exact,through_utc=at(9,30),status="ready",
                                                   reason="fixture",volume_scale=MICROSHARES_PER_SHARE)
        self.assertEqual((result.status,result.value),("unavailable",None))
        # Subtract the large prefix as integers BEFORE projecting to shares.
        result=calculate_regular_session_volume(exact+1,exact,through_utc=at(9,35),
                                                volume_scale=MICROSHARES_PER_SHARE)
        self.assertEqual(result.value,0.000001)
