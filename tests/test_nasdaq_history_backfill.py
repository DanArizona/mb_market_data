"""Offline tests for isolated Nasdaq history acquisition; no network."""
from datetime import date, datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import probe_nasdaq_history_backfill as p

D1=date(2025,12,12)
D2=date(2025,12,13)
D3=date(2025,12,14)
AT=datetime(2026,12,12,18,tzinfo=timezone.utc)
EMPTY=b'<rss><channel><title>Test</title></channel></rss>'
ITEM=b'''<rss><channel><title>Test</title><item>
<ndaq:HaltDate>12/12/2025</ndaq:HaltDate><ndaq:HaltTime>09:30:15 .126</ndaq:HaltTime>
<ndaq:IssueSymbol>TEST</ndaq:IssueSymbol><ndaq:ReasonCode>M</ndaq:ReasonCode>
<ndaq:Mkt>A</ndaq:Mkt></item></channel></rss>'''


def repeated(conflicting=True):
    item=ITEM.split(b"<item>",1)[1].split(b"</item>",1)[0]
    if conflicting:
        item=item.replace(b"<ndaq:ReasonCode>M",b"<ndaq:ReasonCode>T3")
    return ITEM.replace(b"</channel>",b"<item>"+item+b"</item></channel>")


class BackfillTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"archive"
        self.calls=[]
        self.waits=[]

    def fetch(self, day):
        self.calls.append(day)
        return 200, ITEM if day==D1 else EMPTY

    def go(self, dates, budget, fetcher=None):
        return p.run(self.root,dates,budget,fetcher=fetcher or self.fetch,pause=self.waits.append)

    def test_budget_resume_and_pacing(self):
        dates=[D1,D2,D3]
        self.assertEqual(self.go(dates,1)["remaining_dates"],2)
        self.assertEqual(self.go(dates,1)["empty_responses"],1)
        self.assertEqual(self.go(dates,2)["remaining_dates"],0)
        self.assertEqual(self.calls,dates)
        self.assertEqual(self.waits,[61.0]*3)
        self.assertEqual(self.go(dates,3)["verified_completed_queries"],3)
        self.assertEqual(self.calls,dates)

    def test_http_failure_retained_and_retry(self):
        with self.assertRaises(ValueError):
            self.go([D1],1,lambda day:(503,b"<error/>"))
        self.assertIsNone(p.completed(self.root,D1))
        self.assertEqual(len(list(self.root.glob("*/*/raw.xml"))),1)
        self.assertEqual(self.go([D1],1)["remaining_dates"],0)
        self.assertEqual(len(list(self.root.glob("*/*/receipt.json"))),2)

    def test_invalid_response_not_completed(self):
        with self.assertRaises(ValueError):
            self.go([D1],1,lambda day:(200,b"<html/>"))
        self.assertIsNone(p.completed(self.root,D1))

    def test_tamper_detected(self):
        self.go([D1],1)
        next(self.root.glob("*/*/raw.xml")).write_bytes(b"altered")
        with self.assertRaises(ValueError):
            p.plan(self.root,[D1])

    def test_normalized_tamper_detected(self):
        self.go([D1],1)
        next(self.root.glob("*/*/records.json")).write_bytes(b"[]")
        with self.assertRaises(ValueError):
            p.plan(self.root,[D1])

    def test_exclusive_lock(self):
        self.root.mkdir()
        (self.root/"backfill.lock").write_text("existing")
        with self.assertRaises(FileExistsError):
            self.go([D1],1)
        self.assertEqual(self.calls,[])
        self.assertTrue((self.root/"backfill.lock").exists())

    def test_interruption(self):
        def interrupted(day):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.go([D1],1,interrupted)
        self.assertIsNone(p.completed(self.root,D1))
        self.assertFalse((self.root/"backfill.lock").exists())
        self.assertEqual(self.go([D1],1)["remaining_dates"],0)

    def test_parser_exact_date_and_identity(self):
        rows,keys=p.parse(D1,ITEM,AT)
        self.assertEqual(rows[0]["halt_time"],"09:30:15.126")
        self.assertEqual(keys,["TEST@2025-12-12T14:30:15.126000+00:00"])
        with self.assertRaises(ValueError):
            p.parse(D2,ITEM,AT)

    def test_empty_and_duplicate(self):
        self.assertEqual(p.parse(D1,EMPTY,AT),([],[]))
        for conflicting in (False,True):
            rows,keys=p.parse(D1,repeated(conflicting),AT)
            self.assertEqual(len(rows),2)
            self.assertEqual(keys[0],keys[1])
            self.assertEqual([r["reason_code"] for r in rows],["M","T3" if conflicting else "M"])
            self.assertEqual(p.key_statistics(keys),dict(distinct_episodes=1,
                duplicate_episode_rows=1,duplicate_episode_groups=1))

    def test_live_capture_keeps_all_repeated_rows(self):
        result=self.go([D1],1,lambda day:(200,repeated()))
        self.assertEqual(result["episode_rows"],2)
        self.assertEqual(result["distinct_episode_keys"],1)
        self.assertEqual(result["duplicate_episode_rows"],1)
        self.assertEqual(result["duplicate_episode_groups"],1)
        marker=p.completed(self.root,D1)
        folder=self.root/str(D1)/marker["attempt"]
        self.assertEqual((folder/"raw.xml").read_bytes(),repeated())
        self.assertEqual([r["reason_code"] for r in p.load(folder/"records.json")],["M","T3"])

    def legacy_failure(self):
        def reject(day,raw,received):
            raise ValueError("Duplicate episode identity; inspect original XML")
        with self.assertRaises(ValueError):
            p.run(self.root,[D1],1,fetcher=lambda day:(200,repeated()),
                  parser=reject,pause=self.waits.append)
        return next(self.root.glob("*/*/receipt.json")).parent

    def test_offline_recovery_and_resume(self):
        source=self.legacy_failure()
        original=(source/"receipt.json").read_bytes()
        with patch.object(p,"fetch",side_effect=AssertionError("network forbidden")):
            result=p.recover(self.root,D1,source.name)
        self.assertEqual(result["result"],"RECOVERED_LOCAL")
        self.assertEqual(result["network_requests"],0)
        self.assertEqual(result["records"],2)
        self.assertEqual(result["distinct_episodes"],1)
        self.assertEqual((source/"receipt.json").read_bytes(),original)
        self.assertEqual((source/"raw.xml").read_bytes(),repeated())
        marker=p.completed(self.root,D1)
        receipt=p.load(self.root/str(D1)/marker["attempt"]/"receipt.json")
        self.assertEqual(receipt["received_at_utc"],p.load(source/"receipt.json")["received_at_utc"])
        self.assertEqual(receipt["source_receipt_sha256"],p.digest(original))
        self.assertEqual(self.go([D1,D2],1)["remaining_dates"],0)
        self.assertEqual(self.calls,[D2])
        with self.assertRaises(ValueError):
            p.recover(self.root,D1,source.name)

    def test_recovery_rejects_tampered_source(self):
        source=self.legacy_failure()
        (source/"raw.xml").write_bytes(b"altered")
        with self.assertRaises(ValueError):
            p.recover(self.root,D1,source.name)
        self.assertIsNone(p.completed(self.root,D1))

    def test_recovered_provenance_reverified(self):
        source=self.legacy_failure()
        p.recover(self.root,D1,source.name)
        value=p.load(source/"receipt.json")
        value["error"]="changed"
        p.write_json(source/"receipt.json",value)
        with self.assertRaises(ValueError):
            p.completed(self.root,D1)

    def test_legacy_completed_markers_remain_valid(self):
        self.go([D1,D2],2)
        for day in (D1,D2):
            folder=self.root/str(day)
            marker=p.load(folder/"complete.json")
            receipt_path=folder/marker["attempt"]/"receipt.json"
            receipt=p.load(receipt_path)
            for key in ("duplicate_episode_rows","duplicate_episode_groups"):
                receipt.pop(key)
                marker.pop(key)
            marker.pop("distinct_episodes")
            p.write_json(receipt_path,receipt)
            p.write_json(folder/"complete.json",marker)
        done,pending=p.plan(self.root,[D1,D2])
        self.assertEqual(pending,[])
        self.assertEqual([v["distinct_episodes"] for v in done],[1,0])
        self.assertEqual([v["duplicate_episode_rows"] for v in done],[0,0])

    def test_recovery_cli_refuses_network_flags(self):
        with patch.object(p,"recover") as recover:
            for args in (["--fetch"],["--max-requests","1"],["--confirm-exclusive"]):
                with self.assertRaises(SystemExit):
                    p.main(["--start",str(D1),"--end",str(D1),"--recover-attempt","a"*32]+args)
            with self.assertRaises(SystemExit):
                p.main(["--start",str(D1),"--end",str(D2),"--recover-attempt","a"*32])
            recover.assert_not_called()

    def test_range_and_plan_read_only(self):
        self.assertEqual(p.date_range(D1,D3,today=date(2026,12,12)),[D1,D2,D3])
        with self.assertRaises(ValueError):
            p.date_range(D3,D1,today=date(2026,12,12))
        with self.assertRaises(ValueError):
            p.date_range(D1,D3,today=D3)
        self.assertEqual(p.plan(self.root,[D1]),([],[D1]))
        self.assertFalse(self.root.exists())

    def test_cli_requires_explicit_budget_and_exclusivity(self):
        with patch.object(p,"run") as run:
            for args in (["--fetch"],["--fetch","--max-requests","3"],
                         ["--fetch","--confirm-exclusive","--max-requests","0"]):
                with self.assertRaises(SystemExit):
                    p.main(["--start",str(D1),"--end",str(D3)]+args)
            run.assert_not_called()


if __name__=="__main__":
    unittest.main()
