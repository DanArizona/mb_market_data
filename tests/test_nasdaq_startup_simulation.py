"""Validate the isolated retrospective catch-up simulation against real revisions."""
from pathlib import Path
import hashlib
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from simulate_nasdaq_startup_catchup import simulate, read_revisions, first_history
from mb_market_data.acquisition_health import atomic_json
from mb_market_data.nasdaq_halts import HaltFeed, build_url

import test_daily_membership as fixtures


class SimulationTests(fixtures.Fixture):
    def test_counterfactual_only_writes_temporary_database(self):
        self.plan["late_start"]=True
        before=Path(self.plan["journal"]).read_bytes()
        revisions=read_revisions(self.plan)
        record=fixtures.HaltRecord("11/10/2026","09:35:00","NEW","Synthetic","NASDAQ","Q",
                     "LUDP","","11/10/2026","09:40:00","09:40:00",self.at.isoformat(),"HISTORICAL")
        feed=HaltFeed(build_url(self.day),self.at,"HISTORICAL",self.day,
                     b"<rss><channel/></rss>",(record,))
        result=simulate(self.plan,self.at,self.root/"fake_saved_capture.json",feed,revisions)
        self.assertEqual(result["candidate_count"],1)
        self.assertEqual(result["projected_counts"]["hot"],4)
        self.assertEqual(result["identity_validations_assumed"],["NEW"])
        self.assertEqual(result["candidates_never_actually_hot"],["NEW"])
        self.assertEqual(result["real_provider_calls"],0)
        self.assertEqual(Path(self.plan["journal"]).read_bytes(),before)
        self.assertFalse((self.state/"nasdaq").exists())

    def test_raw_capture_hash_is_checked_before_parsing(self):
        root=self.state/"nasdaq"
        captures=root/"captures";captures.mkdir(parents=True)
        atomic_json(root/"binding.json",{"opening_content_sha256":self.plan["opening_content_sha256"],
                                        "eligible_since":self.at.isoformat()})
        path=captures/"first.json"
        raw=b"<rss><channel/></rss>"
        path.with_suffix(".xml").write_bytes(raw)
        atomic_json(path,{"observed_at":self.at.isoformat(),"mode":"HISTORICAL",
                          "url":build_url(self.day),"raw_sha256":hashlib.sha256(raw).hexdigest(),
                          "records":[]})
        cutoff,chosen,feed=first_history(self.plan,root)
        self.assertEqual((cutoff,chosen,feed.records),(self.at,path,()))
        path.with_suffix(".xml").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            first_history(self.plan,root)
