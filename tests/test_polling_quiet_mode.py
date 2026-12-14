"""Synthetic quiet-mode qualification. No desktop, network or real journal."""
from contextlib import nullcontext
from datetime import datetime,timedelta,timezone,date
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from mb_market_data import polling_quiet as q, daily_health as dh
from mb_market_data.polling_alarm import AlarmPolicy,DesktopAlarm
from mb_market_data.acquisition_health import atomic_json

AT=datetime(2026,12,14,15,tzinfo=timezone.utc)
DAY=date(2026,12,14)


def payload(urgent=None,notices=None):
    return dict(urgent=urgent or {},notices=notices or {},text="Synthetic",
                observed_at_utc=AT.isoformat(),status_path="",channel_states={})


class QuietModeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.file=self.root/q.NAME

    def request(self,mode="quiet",**kw):
        value=q.create_request(DAY,mode,at=AT,**kw)
        atomic_json(self.file,value)
        return value

    def test_default_normal_and_timed_expiration(self):
        self.assertEqual(q.read_control(self.file,str(DAY),at=AT)["mode"],"normal")
        request=self.request(minutes=30)
        active=q.read_control(self.file,str(DAY),at=AT+timedelta(minutes=29))
        self.assertTrue(active["active"])
        self.assertEqual(active["request_id"],request["request_id"])
        self.assertEqual(q.read_control(self.file,str(DAY),at=AT+timedelta(minutes=30))["reason"],"expired")

    def test_until_normal_is_day_bounded(self):
        r=self.request(until_normal=True)
        self.assertEqual(r["expires_at_utc"],q.next_midnight(DAY).isoformat())
        self.assertFalse(q.read_control(self.file,str(DAY),at=q.next_midnight(DAY))["active"])
        self.assertFalse(q.read_control(self.file,str(DAY+timedelta(days=1)),at=q.next_midnight(DAY))["active"])
        late=q.next_midnight(DAY)-timedelta(seconds=30)
        r=q.create_request(DAY,"quiet",at=late,minutes=120)
        self.assertEqual(r["expires_at_utc"],q.next_midnight(DAY).isoformat())

    def test_manual_normal_overrides_quiet(self):
        self.request()
        r=self.request("normal")
        view=q.read_control(self.file,str(DAY),at=AT)
        self.assertFalse(view["active"])
        self.assertEqual(view["request_id"],r["request_id"])
        self.assertEqual(view["reason"],"operator_normal")

    def test_malformed_wrong_day_and_future_requests_fail_normal(self):
        r=self.request()
        for change in ({"session_date":"2026-12-13"},{"contract":"other"},
                       {"requested_at_utc":(AT+timedelta(seconds=1)).isoformat()},
                       {"expires_at_utc":(q.next_midnight(DAY)+timedelta(seconds=1)).isoformat()},
                       {"expires_at_utc":"2026-12-14T10:00:00"},{"request_id":"bad"}):
            atomic_json(self.file,dict(r,**change))
            self.assertFalse(q.read_control(self.file,str(DAY),at=AT)["active"])
        self.file.write_text("{",encoding="utf-8")
        self.assertFalse(q.read_control(self.file,str(DAY),at=AT)["active"])
        atomic_json(self.file,[])
        self.assertFalse(q.read_control(self.file,str(DAY),at=AT)["active"])

    def test_invalid_duration_does_not_create_request(self):
        for kw in ({"minutes":0},{"minutes":1441},{"minutes":True},
                   {"minutes":30,"until_normal":True}):
            with self.assertRaises(ValueError):
                q.create_request(DAY,"quiet",at=AT,**kw)
        with self.assertRaises(ValueError):
            q.create_request(DAY,"normal",at=AT,minutes=30)
        self.assertFalse(self.file.exists())

    def test_current_session_plan_gate(self):
        state=self.root/"output"/"daily_session"/str(DAY)
        state.mkdir(parents=True)
        plan=dict(contract="one-unlock-daily-flow-v1",session_date=str(DAY),
                  data_root=str(self.root),state_root=str(state),independent_monitor=True)
        atomic_json(state/"plan.json",plan)
        self.assertEqual(q.current_session_directory(self.root,at=AT),(DAY,state/"health"))
        self.assertFalse((state/"health").exists())
        atomic_json(state/"plan.json",dict(plan,independent_monitor=False))
        with self.assertRaises(ValueError):
            q.current_session_directory(self.root,at=AT)

    def test_ack_requires_matching_recent_monitor_and_request(self):
        self.request(minutes=30)
        mode=q.read_control(self.file,str(DAY),at=AT)
        ready=dict(pid=10,owner_pid=11,alarm_started=True)
        sup=dict(at=AT.isoformat(),pid=10,owner_pid=11,alert_control=mode)
        atomic_json(self.root/"ready.json",ready)
        atomic_json(self.root/"supervisor.json",sup)
        self.assertTrue(q.status(self.root,DAY,at=AT)["confirmed"])
        self.assertFalse(q.status(self.root,DAY,at=AT+timedelta(seconds=6))["confirmed"])
        self.request("normal")
        self.assertFalse(q.status(self.root,DAY,at=AT)["confirmed"])
        atomic_json(self.root/"supervisor.json",dict(sup,alert_control=None))
        self.assertFalse(q.status(self.root,DAY,at=AT)["confirmed"])

    def test_quiet_does_not_clear_latch_or_allow_new_urgent_audio(self):
        policy=AlarmPolicy()
        policy.update(payload({"hot:a":"first"}),0)
        self.assertTrue(policy.sound_due(0))
        policy.set_quiet(True,1)
        self.assertFalse(policy.view(1)["visible"])
        policy.update(payload({"hot:a":"first","uni:b":"new"}),2)
        self.assertFalse(policy.sound_due(100))
        self.assertFalse(policy.view(100)["visible"])
        self.assertEqual(set(policy.current["urgent"]),{"hot:a","uni:b"})
        self.assertEqual(set(policy.unacknowledged),{"hot:a","uni:b"})
        self.assertFalse(policy.dismiss())
        policy.set_quiet(False,101)
        self.assertTrue(policy.view(101)["visible"])
        self.assertTrue(policy.sound_due(101))
        self.assertFalse(policy.sound_due(102))
        self.assertTrue(policy.sound_due(111))

    def test_recovery_during_quiet_returns_silent_notice(self):
        policy=AlarmPolicy()
        policy.set_quiet(True,0)
        policy.update(payload({"hot:a":"first"}),1)
        policy.update(payload(),2)
        self.assertFalse(policy.view(2)["visible"])
        policy.set_quiet(False,3)
        self.assertTrue(policy.view(3)["visible"])
        self.assertIn("first",policy.view(3)["text"])
        self.assertFalse(policy.sound_due(3))
        self.assertTrue(policy.dismiss())
        self.assertFalse(policy.view(3)["visible"])

    def test_existing_five_minute_silence_behavior_preserved(self):
        policy=AlarmPolicy()
        policy.update(payload({"hot:a":"first"}),0)
        policy.silence(1)
        self.assertFalse(policy.sound_due(2))
        self.assertTrue(policy.view(2)["visible"])
        policy.update(payload({"hot:a":"first","uni:b":"new"}),3)
        self.assertTrue(policy.sound_due(3))

    def test_desktop_publish_applies_quiet_atomically(self):
        alarm=DesktopAlarm(sound=lambda:None)
        alarm.publish(payload({"hot:a":"first"}),quiet=True)
        self.assertFalse(alarm.view()["visible"])
        self.assertTrue(alarm.view()["urgent_active"])
        alarm.publish(payload({"hot:b":"new"}),quiet=True)
        self.assertFalse(alarm.view()["visible"])
        alarm.publish(payload({"hot:b":"new"}),quiet=False)
        self.assertTrue(alarm.view()["visible"])

    def test_supervisor_retains_urgent_log_and_acknowledges_quiet(self):
        directory=self.root/"health"
        directory.mkdir()
        atomic_json(directory/q.NAME,q.create_request(DAY,"quiet",at=AT,minutes=30))
        plan=dict(state_root=str(self.root),journal=str(self.root/"synthetic.sqlite3"),session_date=str(DAY))
        child=Mock(pid=20)
        dog=Mock(last_snapshot=None)
        dog.inspect.return_value=dict(state="STOPPED",detail="Synthetic inspector failure")
        alarm=Mock()
        def stop(_seconds):
            (directory/"stop.request").write_text("synthetic",encoding="utf-8")
        with patch.object(dh,"now",return_value=AT), \
             patch.object(dh,"DesktopAlarm",return_value=alarm), \
             patch.object(dh,"MonitorWatchdog",return_value=dog), \
             patch.object(dh.subprocess,"Popen",return_value=child), \
             patch.object(dh.health,"operation_lock",return_value=nullcontext()), \
             patch.object(dh,"stop_monitor_child"), \
             patch.object(dh.time,"sleep",side_effect=stop):
            self.assertEqual(dh.supervise(plan,self.root/"plan.json",21),0)
        value=alarm.publish.call_args.args[0]
        self.assertTrue(alarm.publish.call_args.kwargs["quiet"])
        self.assertIn("monitor:STOPPED",value["urgent"])
        entry=json.loads((directory/"alerts.jsonl").read_text())
        self.assertIn("monitor:STOPPED",entry["urgent"])
        self.assertTrue(q.status(directory,DAY,at=AT)["confirmed"])
        self.assertTrue(q.read_json(directory/"supervisor.json")["alert_control"]["active"])


if __name__=="__main__":
    unittest.main()
