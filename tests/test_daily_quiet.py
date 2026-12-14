"""Offline tests for startup-only polling alarm suppression."""
from contextlib import nullcontext,redirect_stdout
import io,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from mb_market_data import daily_runtime as rt,daily_health as dh


class DailyQuietTests(unittest.TestCase):
    def test_start_flag_is_optional_and_plan_only_never_launches(self):
        args=["start","--opening-proposal","unused-r0.json",
              "--market-data-root","unused-root","--ecfg","unused.ecfg"]
        for extra,expected in (([],False),(["--quiet"],True)):
            with self.subTest(quiet=expected),patch.object(rt,"make_plan",return_value={}), \
                 patch.object(rt,"spawn",side_effect=AssertionError("No launch")), \
                 patch.object(rt.getpass,"getpass",side_effect=AssertionError("No prompt")), \
                 redirect_stdout(io.StringIO()) as out:
                self.assertEqual(rt.main(args+extra),0)
                plan,_=json.JSONDecoder().raw_decode(out.getvalue())
                self.assertEqual(plan.get("quiet") is True,expected)
                self.assertIn("PLAN ONLY",out.getvalue())

    def test_monitor_keeps_alert_history_in_both_modes(self):
        for quiet in (False,True):
            with self.subTest(quiet=quiet),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);directory=root/"health";directory.mkdir()
                plan=dict(state_root=str(root),journal=str(root/"synthetic.sqlite3"))
                if quiet:plan["quiet"]=True
                dog=Mock(last_snapshot=None)
                dog.inspect.return_value=dict(state="STOPPED",detail="Synthetic inspector failure")
                alarm=Mock()
                child=Mock(pid=20)
                def stop(_):
                    (directory/"stop.request").write_text("synthetic")
                with patch.object(dh,"DesktopAlarm",return_value=alarm), \
                     patch.object(dh,"MonitorWatchdog",return_value=dog), \
                     patch.object(dh.subprocess,"Popen",return_value=child), \
                     patch.object(dh.health,"operation_lock",return_value=nullcontext()), \
                     patch.object(dh,"stop_monitor_child"), \
                     patch.object(dh.time,"sleep",side_effect=stop):
                    self.assertEqual(dh.supervise(plan,root/"plan.json",21),0)
                alarm.start.assert_called_once()
                alarm.close.assert_called_once()
                if quiet:alarm.publish.assert_not_called()
                else:self.assertIn("monitor:STOPPED",alarm.publish.call_args.args[0]["urgent"])
                entry=json.loads((directory/"alerts.jsonl").read_text())
                status=dh.read(directory/"supervisor.json")
                self.assertIn("monitor:STOPPED",entry["urgent"])
                self.assertEqual(status["urgent"],entry["urgent"])
                self.assertEqual(status["quiet"],quiet)
                self.assertTrue(dh.read(directory/"ready.json")["alarm_started"])
                dog.inspect.assert_called_once()

    def test_status_identifies_quiet_session(self):
        status=dict(session_date="2026-12-14",pid=1,at="now",
                    phase="STARTING",hot_activated=True,quiet=True)
        self.assertIn("Polling alerts: QUIET",rt.readable_status(status))
        status["quiet"]=False
        self.assertNotIn("Polling alerts: QUIET",rt.readable_status(status))


if __name__=="__main__":
    unittest.main()
