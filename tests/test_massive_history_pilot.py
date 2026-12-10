"""Offline multi-day Massive historical evidence and independent median checks."""
from datetime import timedelta
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import probe_massive_history_pilot as pilot
from test_normalized_history import request_fixture, at, DAY
from mb_market_data.massive_minute_adapter import (
    MinuteLedger, parse_rest_range, parse_rest_snapshot,
)

REQUEST=request_fixture(short_prior=True)
RECEIPT=at(DAY,10,0)
KEY="synthetic-key-no-provider"


def fixture(request,index,*,empty_day=None):
    sessions=request.prior_sessions[index*15:(index+1)*15]
    rows=[]
    for i,s in enumerate(sessions,index*15):
        # Only two regular bars per day; extended-hours bar excluded.
        if s.day!=empty_day:
            rows.extend([
                '{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":1.%06d}'%(pilot._ms(s.opens_at),i),
                '{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":2.000001}'%(pilot._ms(s.closes_at-timedelta(minutes=1))),
            ])
        if s!=sessions[-1]:
            rows.append('{"t":%d,"o":10,"h":11,"l":9,"c":10,"v":9999}'%pilot._ms(s.closes_at))
    return ('{"ticker":"%s","status":"OK","adjusted":false,"resultsCount":%d,"results":[%s]}'
            %(request.symbol,len(rows),",".join(rows))).encode()


class TestMassiveHistoryPilot(unittest.TestCase):
    def test_exact_two_ranges_exclude_target_and_bound_calendar_minutes(self):
        plans=pilot.plan_history(REQUEST,at=RECEIPT)
        self.assertEqual(len(plans),2)
        self.assertEqual([len(p["sessions"]) for p in plans],[15,15])
        self.assertEqual(plans[0]["sessions"][0]["day"],str(REQUEST.prior_sessions[0].day))
        self.assertEqual(plans[1]["sessions"][-1]["day"],str(REQUEST.prior_sessions[-1].day))
        for p in plans:
            self.assertLessEqual(p["possible_minutes"],50000)
            self.assertNotIn("apiKey",p["path"])
            self.assertTrue(p["path"].endswith("adjusted=false&sort=asc&limit=50000"))
        with self.assertRaises(ValueError):
            pilot.plan_history(REQUEST,at=REQUEST.prior_sessions[-1].closes_at)

    def test_two_requests_real_range_provenance_and_every_median(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def transport(path,key):
                i=len(calls)
                calls.append(path)
                self.assertEqual(key,KEY)
                return 200,fixture(REQUEST,i)
            result=pilot.run_history(tmp,REQUEST,KEY,clock=lambda:RECEIPT,transport=transport)
            self.assertEqual(result["result"],"PASS")
            self.assertEqual(result["application_requests"],2)
            self.assertEqual(result["prior_sessions_with_data"],30)
            self.assertEqual(result["regular_minute_bars"],60)
            self.assertEqual(result["independently_matched_points"],78)
            self.assertEqual(result["first_boundary_median"],1.0000145)
            self.assertEqual(result["closing_boundary_median"],3.0000155)
            folder=Path(result["evidence_folder"])
            manifest=json.loads((folder/f"{REQUEST.prior_sessions[0].day}-manifest.json").read_bytes())
            receipt=json.loads((folder/"range-1-receipt.json").read_bytes())
            self.assertEqual(manifest["batches"][0]["rest_start"],receipt["start_utc"])
            self.assertEqual(manifest["batches"][0]["rest_end"],receipt["end_utc"])
            self.assertEqual(manifest["batches"][0]["sha256"],pilot._sha(fixture(REQUEST,0)))
            self.assertEqual(manifest["coverage_proof_sha256"],pilot._sha((folder/"range-1-receipt.json").read_bytes()))
            self.assertEqual(len(list(folder.glob("*-manifest.json"))),30)
            for p in folder.iterdir():
                self.assertNotIn(KEY.encode(),p.read_bytes())

    def test_empty_session_stays_unknown_and_no_reference_pass(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def transport(path,key):
                i=len(calls)
                calls.append(path)
                return 200,fixture(REQUEST,i,empty_day=REQUEST.prior_sessions[0].day)
            r=pilot.run_history(tmp,REQUEST,KEY,clock=lambda:RECEIPT,transport=transport)
            self.assertEqual(r["result"],"REFERENCE_UNAVAILABLE_OR_MISMATCH")
            self.assertEqual(r["prior_sessions_with_data"],29)
            self.assertEqual(r["reference_status"],"unavailable")
            self.assertFalse(r["historical_reference_prepared"])

    def test_http_and_pagination_fail_closed_no_additional_request(self):
        with TemporaryDirectory() as tmp:
            for status,body,expected in ((429,KEY.encode(),"HTTP_ERROR"),
                   (200,fixture(REQUEST,0).replace(b'"resultsCount":',b'"next_url":"https://example.invalid","resultsCount":'),"BLOCKED")):
                calls=[]
                def transport(path,key):
                    calls.append(path)
                    return status,body
                r=pilot.run_history(tmp,REQUEST,KEY,clock=lambda:RECEIPT,transport=transport)
                self.assertEqual((r["result"],r["application_requests"]),(expected,1))
                self.assertEqual(len(calls),1)

    def test_range_projection_does_not_weaken_single_day_guard(self):
        s0,s1=REQUEST.prior_sessions[0],REQUEST.prior_sessions[14]
        kwargs=dict(symbol=REQUEST.symbol,requested_start=s0.opens_at,requested_end=s1.closes_at,
                    received_at=RECEIPT,limit=50000)
        raw=fixture(REQUEST,0)
        with self.assertRaises(ValueError):
            parse_rest_snapshot(raw,**kwargs)
        with self.assertRaises(ValueError):
            parse_rest_range(raw,**{**kwargs,"limit":5000})
        batch=parse_rest_range(raw,**kwargs)
        ledger=MinuteLedger(REQUEST.symbol,s0.day)
        ledger.apply_rest_range_for_session(batch,start=s0.opens_at,end=s0.closes_at)
        self.assertEqual(len(ledger.minute_bars),2)
        self.assertEqual(ledger.batches[0].raw,raw)
        with self.assertRaises(ValueError):
            ledger.apply_rest_range_for_session(batch,start=s0.opens_at,end=s0.closes_at)
        s=REQUEST.prior_sessions[15]
        with self.assertRaises(ValueError):
            MinuteLedger(REQUEST.symbol,s.day).apply_rest_range_for_session(batch,start=s.opens_at,end=s.closes_at)

    def test_cli_default_never_reads_vault_or_fetches(self):
        with patch.object(pilot,"history_request",return_value=REQUEST),patch.object(pilot,"now",return_value=RECEIPT), \
                patch.object(pilot.getpass,"getpass") as prompt,patch.object(pilot,"read_massive_key") as read, \
                patch.object(pilot,"run_history") as run,patch("builtins.print"):
            self.assertEqual(pilot.main(["--target-session",str(DAY),"--ecfg","not-read.ecfg"]),0)
            prompt.assert_not_called()
            read.assert_not_called()
            run.assert_not_called()
