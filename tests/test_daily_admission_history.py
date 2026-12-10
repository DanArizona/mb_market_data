"""Offline admission scheduler with real temporary membership journals."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from mb_market_data.acquisition_health import atomic_json
from mb_market_data.daily_admission_history import (
    AdmissionHistory, configure_admission_history, cutoff, polling_available,
)
from mb_market_data.history_preparation import prepare_volume_history
from mb_market_data.opening_hierarchy import write_opening_proposal
from mb_market_data.quote_observation_store import QuoteObservationStore
from mb_market_data.sampling_membership import SamplingHierarchyRevision
from test_history_preparation import TARGET, CALENDAR, Client, Response, at


class TestAdmissionHistory(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.opens=at(TARGET)
        self.closes=at(TARGET,9,40)
        self.now=self.opens+timedelta(minutes=1)
        self.state=self.root/"state"
        self.state.mkdir()
        self.r0=SamplingHierarchyRevision(session_date=TARGET,revision=0,effective_at=self.opens,
            uni_symbols=("AAA","BBB"),focus_symbols=(),hot_symbols=(),source="offline")
        self.opening=self.root/"r0.json"
        write_opening_proposal(self.opening,self.r0)
        self.plan=configure_admission_history({
            "data_root":str(self.root),"state_root":str(self.state),"session_date":str(TARGET),
            "journal":str(self.root/"quotes.sqlite3"),"opens_at":self.opens.isoformat(),
            "closes_at":self.closes.isoformat(),"opening_path":str(self.opening),
            "opening_content_sha256":self.r0.content_sha256,
            "membership_control":"fixture","channels":["uni","focus","hot"],
        },2)
        self.store=QuoteObservationStore(self.plan["journal"],session_date=TARGET,schema_version=2)
        self.store.initialize()
        with patch("mb_market_data.quote_observation_store._utc_now",return_value=self.opens-timedelta(minutes=10)):
            self.store.record_membership_revision(self.r0)
        self.number=0
        self.client=Client()
        self.factory=Mock(return_value=self.client)
        self.stopped=False
        self.healthy=True

    def publish(self,uni,*,focus=(),hot=(),effective=None):
        self.number+=1
        effective=effective or self.now
        revision=SamplingHierarchyRevision(session_date=TARGET,revision=self.number,effective_at=effective,
            uni_symbols=tuple(uni),focus_symbols=tuple(focus),hot_symbols=tuple(hot),source="offline")
        with patch("mb_market_data.quote_observation_store._utc_now",return_value=min(effective,self.now)-timedelta(milliseconds=1)):
            self.store.record_membership_revision(revision)
        return revision

    def worker(self,**kwargs):
        opts=dict(owner_pid=123,client_factory=self.factory,stop=lambda:self.stopped,
                  clock=lambda:self.now,health=lambda *args:self.healthy,
                  calendar_loader=lambda day:CALENDAR)
        opts.update(kwargs)
        return AdmissionHistory(self.plan,**opts)

    def advance(self,seconds=61):
        self.now+=timedelta(seconds=seconds)

    def test_opt_in_rejects_missing_membership_controls_and_bad_limits(self):
        with self.assertRaises(ValueError):
            configure_admission_history({},1)
        for n in (True,0,41,1.5):
            with self.subTest(n=n),self.assertRaises(ValueError):
                configure_admission_history(self.plan,n)

    def test_existing_uni_tier_changes_and_future_revision_do_not_fetch(self):
        self.publish(("AAA","BBB"),focus=("AAA",),hot=("AAA",))
        worker=self.worker()
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_ADMISSION")
        self.publish(("AAA","BBB","CCC"),focus=("AAA","CCC"),hot=("CCC",),
                     effective=self.now+timedelta(seconds=10))
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_ADMISSION")
        self.factory.assert_not_called()
        self.advance(10)
        result=worker.tick()
        self.assertEqual(result["state"],"READY")
        self.assertEqual([s for s,_ in self.client.calls],["CCC"])
        self.assertEqual(result["request_reservations"],1)

    def test_prioritize_hot_then_focus_and_keep_pacing_budget_across_restart(self):
        self.publish(("AAA","BBB","CCC","DDD","EEE"),focus=("DDD","EEE"),hot=("EEE",))
        first=self.worker()
        self.assertEqual(first.tick()["symbol"],"EEE")
        first.close()
        restarted=self.worker()
        self.assertEqual(restarted.tick()["state"],"WAITING_FOR_SPACING")
        self.advance(59)
        self.assertEqual(restarted.tick()["state"],"WAITING_FOR_SPACING")
        self.advance(1)
        self.assertEqual(restarted.tick()["symbol"],"DDD")
        self.assertEqual(restarted.tick()["symbol"],"CCC")
        ledger=json.loads(restarted.ledger_path.read_text())
        self.assertEqual(ledger["rows"]["CCC"]["acquisition"],"local_only")
        self.assertEqual(len(restarted.reservations()),2)
        self.assertEqual([s for s,_ in self.client.calls],["EEE","DDD"])

    def test_cache_hit_prepares_without_authentication_or_reservation(self):
        prepare_volume_history(self.root,("CCC",),target_session=TARGET,fetch_missing=True,
            client_factory=Client,calendar_loader=lambda day:CALENDAR,now_factory=lambda:self.now)
        self.publish(("AAA","BBB","CCC"))
        result=self.worker().tick()
        self.assertEqual(result["state"],"READY")
        self.assertEqual(result["request_reservations"],0)
        self.factory.assert_not_called()

    def test_demotion_and_readmission_never_repeat_an_attempt(self):
        self.publish(("AAA","BBB","CCC"))
        worker=self.worker()
        worker.tick()
        self.advance()
        self.publish(("AAA","BBB"))
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_ADMISSION")
        self.advance()
        self.publish(("AAA","BBB","CCC"))
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_ADMISSION")
        self.assertEqual(len(self.client.calls),1)

    def test_health_owner_stop_and_close_cutoff_block_requests(self):
        self.publish(("AAA","BBB","CCC"))
        worker=self.worker()
        self.healthy=False
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_POLLING")
        self.healthy=True
        self.stopped=True
        self.assertEqual(worker.tick()["reason"],"OWNER_STOP")
        self.stopped=False
        self.now=cutoff(self.plan)
        self.assertEqual(worker.tick()["reason"],"CLOSE_CUTOFF")
        self.factory.assert_not_called()

    def test_symbol_removed_during_client_initialization_is_deferred(self):
        self.publish(("AAA","BBB","CCC"))
        def factory():
            self.advance(1)
            self.publish(("AAA","BBB"))
            return self.client
        worker=self.worker(client_factory=factory)
        self.assertEqual(worker.tick()["state"],"DEFERRED")
        self.assertEqual(self.client.calls,[])
        self.assertEqual(worker.reservations(),())

    def test_stop_after_reservation_retains_budget_without_claiming_provider_call(self):
        self.publish(("AAA","BBB","CCC"))
        worker=self.worker()
        original=worker.save
        def save():
            original()
            if worker.ledger["rows"].get("CCC",{}).get("state")=="RESERVED":
                self.stopped=True
        with patch.object(worker,"save",side_effect=save):
            result=worker.tick()
        self.assertEqual(result["request_reservations"],1)
        self.assertEqual(result["confirmed_application_calls"],0)
        self.assertEqual(self.client.calls,[])
        self.assertEqual(worker.ledger["rows"]["CCC"]["state"],"INCOMPLETE")

    def test_http_rate_limit_latches_and_survives_restart(self):
        self.client.replies["CCC"]=Response({},status=429)
        self.publish(("AAA","BBB","CCC","DDD"))
        worker=self.worker()
        result=worker.tick()
        self.assertEqual(result["state"],"INCOMPLETE")
        self.assertEqual(result["reason"],"PROVIDER_BACKOFF")
        self.advance()
        self.assertEqual(self.worker().tick()["reason"],"PROVIDER_BACKOFF")
        self.assertEqual([s for s,_ in self.client.calls],["CCC"])

    def test_crash_after_reservation_does_not_reissue_same_symbol(self):
        self.publish(("AAA","BBB","CCC"))
        with patch.object(self.client,"price_history",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.worker().tick()
        self.advance()
        worker=self.worker()
        self.assertEqual(worker.tick()["state"],"WAITING_FOR_ADMISSION")
        self.assertEqual(len(worker.reservations()),1)
        self.assertEqual(worker.ledger["rows"]["CCC"]["state"],"RESERVED")

    def test_authentication_failure_does_not_repeat_or_consume_request_budget(self):
        self.publish(("AAA","BBB","CCC","DDD"))
        factory=Mock(side_effect=RuntimeError("PRIVATE-CANARY"))
        worker=self.worker(client_factory=factory)
        report=worker.tick()
        self.assertEqual(report["reason"],"AUTHORIZATION_UNAVAILABLE")
        self.assertEqual(report["request_reservations"],0)
        self.assertNotIn("PRIVATE-CANARY",worker.ledger_path.read_text())
        self.advance()
        self.assertEqual(self.worker(client_factory=factory).tick()["state"],"STOPPED")
        factory.assert_called_once()

    def test_polling_gate_requires_fresh_owned_current_healthy_workers(self):
        status={"pid":123,"session_date":str(TARGET),"at":self.now.isoformat(),
                "phase":"COLLECTING_DEGRADED","workers":{},"health":{"journal_read":"OK","channels":{}}}
        for i,c in enumerate(self.plan["channels"],1):
            status["workers"][c]={"pid":i,"exit_code":None,"api_state":"AVAILABLE"}
            status["health"]["channels"][c]={"state":"RUNNING","candidate_pids":[i],
                "current_members":1,"missing_slot_count":2,"latest_outcomes":{}}
        path=self.state/"status.json"
        atomic_json(path,status)
        self.assertTrue(polling_available(self.plan,123,self.now))
        self.assertFalse(polling_available(self.plan,124,self.now))
        self.assertFalse(polling_available(self.plan,123,self.now+timedelta(seconds=16)))
        status["workers"]["hot"]["api_state"]="RATE_LIMIT_BACKOFF"
        atomic_json(path,status)
        self.assertFalse(polling_available(self.plan,123,self.now))
        status["workers"]["hot"]["api_state"]="AVAILABLE"
        status["health"]["channels"]["hot"]["latest_outcomes"]={"request_error":1}
        atomic_json(path,status)
        self.assertFalse(polling_available(self.plan,123,self.now))

    def test_invalid_ledger_identity_fails_closed(self):
        self.publish(("AAA","BBB","CCC"))
        worker=self.worker()
        worker.tick()
        ledger=json.loads(worker.ledger_path.read_text())
        ledger["max_requests"]=3
        atomic_json(worker.ledger_path,ledger)
        with self.assertRaises(ValueError):
            self.worker()
        self.assertEqual(len(self.client.calls),1)


if __name__=="__main__":
    unittest.main()
