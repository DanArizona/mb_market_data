"""Offline exact-arithmetic and retained-evidence tests. No network or credentials."""
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import probe_massive_second_rollup as p

START=p._ms(datetime(2026,12,9,14,30,tzinfo=timezone.utc))
END=START+p.MINUTE
AT=datetime(2026,12,13,16,0,tzinfo=timezone.utc)
KEY="synthetic-test-key-never-written"


def row(t, o=10, h=12, l=9, c=11, v=0.125001, n=2):
    return dict(t=t,o=o,h=h,l=l,c=c,v=v,n=n)


def payload(rows, **overrides):
    value=dict(ticker="MSFT",status="OK",adjusted=False,resultsCount=len(rows),
               queryCount=len(rows),results=rows)
    value.update(overrides)
    return json.dumps(value).encode()


SECOND_ROWS=[row(START),row(START+2000,o=11,h=13,l=10,c=12,v=2.250002,n=3)]
MINUTE_ROW=row(START,o=10,h=13,l=9,c=12,v=2.375003,n=5)


class SecondRollupTests(unittest.TestCase):
    def test_sparse_rollup_exact_microshares_and_counts(self):
        seconds=p.parse_rest(payload(SECOND_ROWS),START,END,p.SECOND)
        native=p.parse_rest(payload([MINUTE_ROW]),START,END,p.MINUTE)
        derived=p.rollup(seconds)
        self.assertEqual(len(seconds),2)
        self.assertEqual(derived,native)
        self.assertEqual(derived[START].volume_micros,2375003)
        self.assertEqual(derived[START].transactions,5)
        self.assertTrue(p.compare(derived,native)["exact_agreement"])

    def test_minute_boundary_and_order(self):
        rows=[row(START+59000),row(END,o=11,h=13,l=10,c=12)]
        parsed=p.parse_rest(payload(rows),START,END+p.MINUTE,p.SECOND)
        self.assertEqual(set(p.rollup(parsed)),{START,END})
        with self.assertRaises(ValueError):
            p.parse_rest(payload(rows[::-1]),START,END+p.MINUTE,p.SECOND)

    def test_wrong_identity_adjustment_and_pagination(self):
        for override in (dict(ticker="OTHER"),dict(adjusted=True),
                         dict(status="ERROR"),dict(next_url="https://example.invalid"),
                         dict(resultsCount=3),dict(queryCount=p.LIMIT)):
            with self.subTest(override=override),self.assertRaises(ValueError):
                p.parse_rest(payload(SECOND_ROWS,**override),START,END,p.SECOND)

    def test_invalid_timestamp_and_duplicate(self):
        for rows in ([row(START+1)],[row(END)],[row(START-1000)],
                     [row(START),row(START)]):
            with self.assertRaises(ValueError):
                p.parse_rest(payload(rows),START,END,p.SECOND)

    def test_invalid_prices_volume_and_transactions(self):
        for bad in (row(START,h=8),row(START,v=-1),row(START,v=0.0000001),
                    row(START,v="1.25"),row(START,n=-1),row(START,n=True)):
            with self.assertRaises(ValueError):
                p.parse_rest(payload([bad]),START,END,p.SECOND)

    def test_missing_transactions_are_unknown_not_zero(self):
        rows=[dict(r) for r in SECOND_ROWS]
        rows[0].pop("n")
        derived=p.rollup(p.parse_rest(payload(rows),START,END,p.SECOND))
        native=p.parse_rest(payload([MINUTE_ROW]),START,END,p.MINUTE)
        result=p.compare(derived,native)
        self.assertIsNone(derived[START].transactions)
        self.assertEqual(result["fields"]["transactions"]["unknown"],1)
        self.assertFalse(result["exact_agreement"])

    def test_missing_minute_and_numerical_difference_are_review(self):
        native=p.parse_rest(payload([MINUTE_ROW]),START,END,p.MINUTE)
        missing=p.compare({},native)
        self.assertFalse(missing["exact_agreement"])
        self.assertEqual(missing["reference_only_minutes"],[START])
        derived=p.rollup(p.parse_rest(payload([row(START)]),START,END,p.SECOND))
        result=p.compare(derived,native)
        self.assertFalse(result["exact_agreement"])
        self.assertEqual(result["total_volume_difference_shares"],"-2.250002")
        self.assertEqual(result["fields"]["volume_micros"]["exact_matches"],0)

    def test_retained_reference_receipt_and_flat_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=root/p.HISTORY_PATH
            folder.mkdir(parents=True)
            rplan=dict(host=p.HOST,symbol=p.SYMBOL,limit=p.LIMIT,
                       start_utc=datetime.fromtimestamp(START/1000,timezone.utc).isoformat(),
                       end_utc=datetime.fromtimestamp(END/1000,timezone.utc).isoformat(),
                       path=f"/v2/aggs/ticker/MSFT/range/1/minute/{START}/{END-1}?adjusted=false&sort=asc&limit={p.LIMIT}")
            raw=payload([MINUTE_ROW])
            (folder/"plan.json").write_bytes(p._json({"ranges":[{},rplan]}))
            (folder/"result.json").write_bytes(p._json(dict(result="PASS",
                historical_reference_prepared=True,ranges=[{},dict(raw_sha256=p._sha(raw))])))
            (folder/"range-2-receipt.json").write_bytes(p._json(dict(**rplan,http_status=200,
                raw_sha256=p._sha(raw),started_at_utc=AT.isoformat(),received_at_utc=AT.isoformat())))
            (folder/"range-2-raw.json").write_bytes(raw)
            flat=gzip.compress(("ticker,volume,open,close,high,low,window_start,transactions\n"
                                f"MSFT,2.375003,10,12,13,9,{START*1000000},5\n").encode())
            path=root/p.FLAT_PATH
            path.parent.mkdir(parents=True)
            path.write_bytes(flat)
            with patch.object(p,"FLAT_SHA",p._sha(flat)):
                reference,proof=p.read_reference(root,START,END)
                self.assertEqual(proof["reference_exact_fields"],6)
                self.assertEqual(reference[START].volume_micros,2375003)
                (folder/"range-2-raw.json").write_bytes(raw+b" ")
                with self.assertRaises(ValueError):
                    p.read_reference(root,START,END)
                (folder/"range-2-raw.json").write_bytes(raw)
                path.write_bytes(flat+b" ")
                with self.assertRaises(ValueError):
                    p.read_reference(root,START,END)

    def go(self, root, raw, status=200):
        plan=dict(path="/synthetic",start_ms=START,end_ms_exclusive=END,possible_seconds=60)
        reference=p.parse_rest(payload([MINUTE_ROW]),START,END,p.MINUTE)
        calls=[]
        def transport(path,key):
            calls.append((path,key))
            return status,raw
        result=p.run(root,plan,reference,KEY,clock=lambda:AT,transport=transport)
        self.assertEqual(calls,[("/synthetic",KEY)])
        self.assertEqual(result["application_requests"],1)
        return result,Path(result["evidence_folder"])

    def test_run_retains_raw_receipt_and_derived_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw=payload(SECOND_ROWS)
            result,folder=self.go(tmp,raw)
            self.assertEqual(result["result"],"PASS")
            self.assertEqual(result["omitted_second_intervals"],58)
            self.assertEqual((folder/"raw.json").read_bytes(),raw)
            receipt=json.loads((folder/"receipt.json").read_bytes())
            self.assertEqual(receipt["raw_sha256"],p._sha(raw))
            self.assertEqual(receipt["received_at_utc"],AT.isoformat())
            self.assertEqual(json.loads((folder/"derived-minute.json").read_bytes())[0]["volume_micros"],2375003)
            self.assertTrue(all(KEY.encode() not in f.read_bytes() for f in folder.iterdir()))

    def test_mismatch_keeps_raw_and_invalid_response_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw=payload([row(START)])
            report,folder=self.go(tmp,raw)
            self.assertEqual(report["result"],"REVIEW")
            self.assertEqual((folder/"raw.json").read_bytes(),raw)
            bad=payload(SECOND_ROWS,next_url="https://example.invalid")
            report,folder=self.go(tmp,bad)
            self.assertEqual(report["result"],"BLOCKED")
            self.assertEqual((folder/"raw.json").read_bytes(),bad)

    def test_http_error_and_key_echo(self):
        with tempfile.TemporaryDirectory() as tmp:
            report,folder=self.go(tmp,b"",403)
            self.assertEqual(report["result"],"HTTP_ERROR")
            self.assertFalse((folder/"raw.json").exists())
            report,folder=self.go(tmp,KEY.encode())
            self.assertEqual(report["result"],"UNSAFE_OR_OVERSIZED_RESPONSE")
            self.assertFalse((folder/"raw.json").exists())
            self.assertTrue(all(KEY.encode() not in f.read_bytes() for f in folder.iterdir()))

    def test_plan_only_never_fetches_or_unlocks(self):
        with patch.object(p,"build_plan",return_value=({"possible_seconds":23400},{})), \
             patch.object(p,"run",side_effect=AssertionError("network forbidden")), \
             patch.object(p,"read_massive_key",side_effect=AssertionError("vault forbidden")):
            self.assertEqual(p.main([]),0)


if __name__=="__main__":
    unittest.main()
