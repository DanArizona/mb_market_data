"""Offline preparation from exact, coverage-certified normalized evidence."""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import unittest

from mb_market_data.history_stats import HistoryRequest, SessionSpec
from mb_market_data.indicator_inputs import CandleInputBar, CandleInputSnapshot, CandleBasis
from mb_market_data.massive_minute_adapter import (
    CertifiedCoverage, MASSIVE_CANDLE_BASIS, MinuteLedger, parse_rest_snapshot,
)
from mb_market_data.normalized_history import prepare_normalized_history
from mb_market_data.observation_overlay import ET

DAY = date(2026,12,10)
SYMBOL = "AAA"
BASIS = MASSIVE_CANDLE_BASIS


def at(day, h, m, s=0):
    return datetime(day.year,day.month,day.day,h,m,s,tzinfo=ET)


def request_fixture(target=DAY, *, short_prior=False, short_target=False):
    # Explicit synthetic schedules, not an assertion of actual exchange holidays.
    days = []
    d = target - timedelta(days=1)
    while len(days) < 30:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    prior = tuple(SessionSpec(d,at(d,9,30),at(d,13 if short_prior and i==0 else 16,0))
                  for i,d in enumerate(days))
    return HistoryRequest(SYMBOL,SessionSpec(target,at(target,9,30),at(target,13 if short_target else 16,0)),
                          prior,calendar_version="synthetic-schedules",
                          provider=BASIS.provider,volume_basis=BASIS.volume_basis)


def candle(day, h, m, micros):
    return CandleInputBar(SYMBOL,at(day,h,m),10,11,9,10,micros)


def snapshot_fixture(request, *, include_tail=False):
    result = {}
    for i,s in enumerate(request.prior_sessions):
        day=s.day
        bars=[candle(day,0,0,99_000_000),candle(day,9,30,1_000_000+i),
              candle(day,9,35,2_000_000)]
        if include_tail and s.closes_at.hour==16:
            bars.append(candle(day,15,55,10_000_000))
        bars.append(candle(day,s.closes_at.hour,0,88_000_000))
        end=s.closes_at+timedelta(minutes=5)
        result[day]=CandleInputSnapshot(BASIS,SYMBOL,day,at(day,0,0),end,
                            end+timedelta(seconds=1),f"{i+1:064x}",tuple(bars))
    return result


def prepare(request, sources):
    return prepare_normalized_history(request,sources,prepared_at_utc=at(request.target.day,9,0))


class TestNormalizedHistory(unittest.TestCase):
    def test_exact_same_time_and_full_day_medians(self):
        request=request_fixture()
        sources=snapshot_fixture(request)
        result=prepare(request,sources)
        self.assertEqual(result.status,"ready")
        self.assertEqual(len(result.points),78)
        self.assertEqual(len(result.source_ids),30)
        self.assertEqual(result.points[0].median_volume,1.0000145)
        self.assertEqual(result.points[1].median_volume,3.0000145)
        self.assertEqual(result.points[-1].median_volume,3.0000145)
        self.assertEqual((result.points[-1].reported_intervals,result.points[-1].omitted_intervals),(60,2280))
        self.assertEqual(result.points[-1].contributing_sessions,30)
        self.assertEqual(result.point_at(at(DAY,9,40)),result.points[1])
        self.assertNotEqual(result.request_key,request.request_key)
        self.assertEqual(result.provider,BASIS.provider)
        self.assertEqual(result.volume_basis,BASIS.volume_basis)

    def test_shortened_prior_and_target_schedules(self):
        request=request_fixture(short_prior=True)
        result=prepare(request,snapshot_fixture(request,include_tail=True))
        short=request.prior_sessions[0].day
        self.assertEqual(result.point_at(at(DAY,13,0)).short_sessions,())
        self.assertEqual(result.point_at(at(DAY,13,5)).short_sessions,(short,))
        self.assertEqual(result.points[-1].median_volume,13.0000145)
        self.assertEqual(result.points[-1].short_sessions,(short,))
        shortened=request_fixture(short_target=True)
        short_result=prepare(shortened,snapshot_fixture(shortened))
        self.assertEqual(len(short_result.points),42)
        self.assertIsNone(short_result.point_at(at(DAY,16,0)))

    def test_missing_empty_incomplete_and_zero_are_distinct(self):
        request=request_fixture()
        sources=snapshot_fixture(request)
        d0,d1,d2,d3=[s.day for s in request.prior_sessions[:4]]
        del sources[d0]
        sources[d1]=replace(sources[d1],candles=())
        sources[d2]=replace(sources[d2],covered_end_utc=at(d2,9,40),
                            candles=(candle(d2,9,30,100),))
        sources[d3]=replace(sources[d3],candles=(candle(d3,9,30,0),))
        result=prepare(request,sources)
        self.assertEqual(result.status,"unavailable")
        self.assertTrue(all(p.median_volume is None and p.contributing_sessions==27
                            and p.missing_sessions==(d0,d1,d2) for p in result.points))
        self.assertEqual(len(result.source_ids),29)
        # A returned zero-volume bar is evidence, unlike an entirely empty day.
        zero_sources={s.day:replace(snapshot_fixture(request)[s.day],
                                     candles=(candle(s.day,9,30,0),))
                      for s in request.prior_sessions}
        zero=prepare(request,zero_sources)
        self.assertEqual(zero.status,"ready")
        self.assertEqual(zero.points[-1].median_volume,0)

    def test_reject_identity_basis_future_and_unexpected_sessions(self):
        request=request_fixture()
        sources=snapshot_fixture(request)
        d=next(iter(sources))
        snap=sources[d]
        for replacement in (
            replace(snap,symbol="BBB",candles=()),
            replace(snap,basis=CandleBasis("Other","different")),
            replace(snap,received_at_utc=at(DAY,10,0)),
        ):
            with self.subTest(replacement=replacement),self.assertRaises(ValueError):
                prepare(request,{**sources,d:replacement})
        with self.assertRaises(ValueError):
            prepare(request,{**sources,DAY:snap})
        with self.assertRaises(ValueError):
            prepare(request,{**sources,d:None})
        with self.assertRaises(ValueError):
            prepare_normalized_history(request,sources,prepared_at_utc=at(d,9,0))
        with self.assertRaises(ValueError):
            prepare(replace(request,lookback_sessions=29,prior_sessions=request.prior_sessions[1:]),sources)

    def test_fingerprint_tracks_selected_evidence_and_correction(self):
        request=request_fixture()
        sources=snapshot_fixture(request)
        first=prepare(request,sources)
        self.assertEqual(first,prepare(request,dict(reversed(tuple(sources.items())))))
        d=request.prior_sessions[14].day
        old=sources[d]
        corrected=replace(old,source_payload_sha256="f"*64,
                          candles=tuple(replace(b,volume_micros=20_000_000)
                                        if b.start_et.hour==9 and b.start_et.minute==30 else b
                                        for b in old.candles))
        revised=prepare(request,{**sources,d:corrected})
        self.assertEqual(first.request_key,revised.request_key)
        self.assertNotEqual(first.source_fingerprint,revised.source_fingerprint)
        self.assertEqual(first.points[0].median_volume,1.0000145)
        self.assertEqual(revised.points[0].median_volume,1.0000155)
        json.dumps(revised.to_dict(),allow_nan=False)

    def test_unrepresentable_exact_median_fails_closed(self):
        request=request_fixture()
        sources=snapshot_fixture(request)
        for s in request.prior_sessions:
            sources[s.day]=replace(sources[s.day],
                candles=(candle(s.day,9,30,1_000_000_000_000_000_001),))
        with self.assertRaisesRegex(ValueError,"median exceeds numeric publication precision"):
            prepare(request,sources)

    def test_complete_massive_rest_minute_evidence_prepares_reference(self):
        request=request_fixture(short_prior=True)
        sources={}
        for i,s in enumerate(request.prior_sessions):
            day=s.day
            # JSON numeric volume, not float-rounded native input.
            t=int(s.opens_at.timestamp()*1000)
            raw=('{"ticker":"AAA","status":"OK","adjusted":false,"resultsCount":1,'
                 '"results":[{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":1.%06d}]}'%(t,i)).encode()
            receipt=s.closes_at+timedelta(seconds=5)
            batch=parse_rest_snapshot(raw,symbol=SYMBOL,requested_start=s.opens_at,
                    requested_end=s.closes_at,received_at=receipt,limit=5000)
            ledger=MinuteLedger(SYMBOL,day)
            ledger.apply(batch)
            proof=CertifiedCoverage(SYMBOL,day,s.opens_at,s.closes_at,receipt,batch.payload_sha256)
            evidence=ledger.five_minute_evidence(proof,observed_at=receipt)
            sources[day]=evidence.to_indicator_input()
            self.assertEqual(evidence.bars[0].volume,Decimal("1."+f"{i:06d}"))
        baseline=prepare(request,sources)
        self.assertEqual(baseline.status,"ready")
        self.assertEqual(baseline.points[0].median_volume,1.0000145)
        self.assertEqual(baseline.points[-1].median_volume,1.0000145)
        self.assertEqual(baseline.points[-1].short_sessions,(request.prior_sessions[0].day,))
