"""Synthetic cohort tests; no provider calls, credentials or production data."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import gzip
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import probe_massive_second_cohort as c

p=c.p
AT=datetime(2026,12,13,22,0,tzinfo=timezone.utc)
OPEN=datetime(2026,12,4,14,30,tzinfo=timezone.utc)
CLOSE=datetime(2026,12,4,21,0,tzinfo=timezone.utc)
START=p._ms(OPEN)
END=p._ms(CLOSE)
KEY="synthetic-key-never-written"


def flat(rows):
    return gzip.compress((",".join(c.HEADER)+"\n"+"\n".join(rows)+"\n").encode())


def line(symbol,stamp,volume="3.125001",transactions="5"):
    return f"{symbol},{volume},10,12,13,9,{stamp*1000000},{transactions}"


def payload(symbol, rows):
    return json.dumps(dict(ticker=symbol,status="OK",adjusted=False,
        resultsCount=len(rows),queryCount=len(rows),results=rows)).encode()


def sec(t,volume=1.125001,n=2):
    return dict(t=t,o=10,h=13,l=9,c=12,v=volume,n=n)


class CohortTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.flat_path=self.root/c.FLAT_PATH
        self.flat_path.parent.mkdir(parents=True)
        self.raw=flat([line("GOVX",START),line("AGXI",START+p.MINUTE),
                       line("GOVX",START-p.MINUTE),line("OTHER",START)])
        self.flat_path.write_bytes(self.raw)

    def plans(self,symbols=("GOVX","AGXI"),expected_sha=None):
        calendar=SimpleNamespace(target=SimpleNamespace(day=c.DAY,opens_at=OPEN,closes_at=CLOSE))
        with patch.object(p,"load_history_calendar",return_value=calendar):
            return c.build_plans(self.root,symbols,at=AT,expected_sha=expected_sha)

    def test_plan_sparse_reference_and_exact_digest(self):
        plans,refs,digest=self.plans(("GOVX","AGXI","NCI"))
        self.assertEqual(digest,p._sha(self.raw))
        self.assertEqual([r["symbol"] for r in plans],["GOVX","AGXI","NCI"])
        self.assertEqual([len(refs[s]) for s in refs],[1,1,0])
        self.assertEqual(plans[0]["reference"]["omitted_minute_intervals"],389)
        self.assertEqual(plans[0]["possible_seconds"],23400)
        self.assertTrue(plans[2]["reference"]["reference_empty"])
        self.assertIn(f"/GOVX/range/1/second/{START}/{END-1}",plans[0]["path"])
        with self.assertRaises(ValueError):
            self.plans(expected_sha="0"*64)

    def test_roster_rejects_duplicates_and_unknowns(self):
        for bad in ((),("GOVX","GOVX"),("MSFT",)):
            with self.assertRaises(ValueError):
                c.validate_symbols(bad)

    def test_flat_duplicate_and_invalid_precision(self):
        for rows in ([line("GOVX",START)]*2,
                     [line("GOVX",START,volume="0.0000001")]):
            with self.assertRaises(ValueError):
                c.read_flat(flat(rows),START,END,("GOVX",))

    def test_rest_expected_ticker(self):
        raw=payload("AGXI",[sec(START)])
        self.assertEqual(len(p.parse_rest(raw,START,END,p.SECOND,symbol="AGXI")),1)
        with self.assertRaises(ValueError):
            p.parse_rest(raw,START,END,p.SECOND,symbol="GOVX")

    def test_diagnostics_keep_unmatched_minutes_and_unknown_counts(self):
        plans,refs,_=self.plans()
        seconds=p.parse_rest(payload("GOVX",[sec(START,n=None),sec(START+p.MINUTE)]),
                             START,END,p.SECOND,symbol="GOVX")
        d=c.diagnostics(seconds,refs["GOVX"])
        self.assertEqual(d["derived_only_minutes"],[START+p.MINUTE])
        self.assertEqual(d["groups"]["16+ omitted"]["minutes"],1)
        self.assertEqual(d["matched_minute_diagnostics"]["volume_deficit_shares"],"2")
        self.assertEqual(d["matched_minute_diagnostics"]["unknown_transaction_minutes"],1)
        self.assertEqual(d["reference_only_minutes"],[])
        self.assertTrue(c.diagnostics({}, {})["empty_both"])
        self.assertEqual(c.diagnostics({},refs["GOVX"])["reference_only_minutes"],[START])

    def test_complete_comparisons_include_review_and_empty_data(self):
        plans,refs,_=self.plans(("GOVX","NCI"))
        calls,waits=[],[]
        def runner(root,plan,reference,key,*,day,symbol):
            def fetch(path,secret):
                calls.append(symbol)
                return 200,payload(symbol,[sec(START)] if symbol=="GOVX" else [])
            return p.run(root,plan,reference,key,day=day,symbol=symbol,
                         transport=fetch,clock=lambda:AT)
        result=c.run_batch(self.root/"out",plans,refs,KEY,runner=runner,pause=waits.append)
        self.assertEqual(calls,["GOVX","NCI"])
        self.assertEqual(waits,[c.PAUSE_SECONDS])
        self.assertEqual(result["application_requests"],2)
        self.assertEqual(result["result"],"COMPARISONS_COMPLETE")
        self.assertEqual(result["completed_symbols"],calls)
        self.assertFalse(result["cross_resolution_equivalence_all"])
        self.assertEqual(result["results"][1]["data_disposition"],"NO_DATA_BOTH")
        for r in result["results"]:
            folder=Path(r["evidence_folder"])
            self.assertTrue((folder/"diagnostic.json").is_file())
            self.assertEqual(json.loads((folder/"receipt.json").read_bytes())["symbol"],r["symbol"])
            self.assertTrue(all(KEY.encode() not in f.read_bytes() for f in folder.iterdir()))

    def test_failed_request_stops_remaining_symbols(self):
        plans,refs,_=self.plans()
        calls=[]
        def runner(root,plan,reference,key,*,day,symbol):
            calls.append(symbol)
            return p.run(root,plan,reference,key,day=day,symbol=symbol,
                         transport=lambda *_:(429,b""),clock=lambda:AT)
        result=c.run_batch(self.root/"out",plans,refs,KEY,runner=runner,pause=lambda _:None)
        self.assertEqual(calls,["GOVX"])
        self.assertEqual(result["result"],"STOPPED")
        self.assertEqual(result["application_requests"],1)
        self.assertEqual(result["unattempted_symbols"],["AGXI"])

    def test_plan_only_no_unlock_and_fetch_requires_digest(self):
        with patch.object(c,"build_plans",return_value=([],{},"a"*64)) as build, \
             patch.object(c,"run_batch",side_effect=AssertionError("network forbidden")), \
             patch.object(p,"read_massive_key",side_effect=AssertionError("vault forbidden")):
            self.assertEqual(c.main([]),0)
            self.assertEqual(c.main(["--fetch"]),1)
            self.assertEqual(build.call_count,1)


if __name__=="__main__":
    unittest.main()
