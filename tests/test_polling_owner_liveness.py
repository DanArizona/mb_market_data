"""Offline tests: stale timestamp is not proof that a Windows owner died.

The native process test uses only a short-lived synthetic parent/child.
No market data, credentials, actual controller, or real polling is involved.
"""
from contextlib import redirect_stdout
from datetime import datetime,timedelta,timezone
import io,json,os,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from mb_market_data.daily_worker_liveness import (
    ControllerProcess,controller_process,OwnerHeartbeatGuard,WorkerControl)


class ProcessBackedGuardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.origin=datetime(2026,12,14,15,44,9,tzinfo=timezone.utc)
        self.elapsed=0
        self.receipt=dict(pid=123,active=True,at=self.origin.isoformat())
        self.reader=Mock(side_effect=lambda _:dict(self.receipt))
        self.process=Mock(return_value=None)
        self.events=[]
        self.guard=OwnerHeartbeatGuard(self.root,pid=123,reader=self.reader,
            clock=lambda:self.origin+timedelta(seconds=self.elapsed),
            monotonic=lambda:self.elapsed,sleep=self.advance,emit=self.events.append,
            process_check=self.process)

    def advance(self,seconds):
        self.elapsed+=seconds

    def test_stale_valid_owner_continues_through_incident_and_logs_recovery(self):
        self.assertTrue(self.guard.available())
        for elapsed in (30,41.056,41.636,90,300):
            self.elapsed=elapsed
            self.assertTrue(self.guard.available())
            self.assertEqual(self.guard.last_at,self.origin)
            self.assertIsNone(self.guard.reason)
        self.assertEqual([e["event"] for e in self.events],["heartbeat_stale_continuing"])
        self.receipt["at"]=(self.origin+timedelta(seconds=300)).isoformat()
        self.assertTrue(self.guard.available())
        self.assertEqual([e["event"] for e in self.events],
                         ["heartbeat_stale_continuing","heartbeat_fresh_again"])

    def test_process_exit_stops_even_with_fresh_active_receipt(self):
        self.assertTrue(self.guard.available())
        self.process.return_value="owner_process_exited"
        self.assertFalse(self.guard.available())
        self.assertEqual(self.guard.reason,"owner_process_exited")
        self.process.return_value=None
        self.assertFalse(self.guard.available())

    def test_replaced_or_inactive_owner_stops_even_with_live_process(self):
        for change,reason in ((dict(pid=124),"owner_replaced"),(dict(active=False),"owner_inactive")):
            with self.subTest(reason=reason):
                self.guard.reason=None
                self.receipt=dict(pid=123,active=True,at=self.origin.isoformat(),**{})
                self.receipt.update(change)
                self.assertFalse(self.guard.available())
                self.assertEqual(self.guard.reason,reason)

    def test_unverified_process_never_authorizes_stale_or_fresh_receipt(self):
        self.process.return_value="owner_process_unverified"
        self.assertFalse(self.guard.available())
        self.assertEqual(self.guard.reason,"owner_process_unverified")
        self.reader.assert_not_called()

    def test_unreadable_receipt_remains_bounded_even_with_live_process(self):
        self.assertTrue(self.guard.available())
        self.reader.side_effect=PermissionError("synthetic read error")
        self.elapsed=29
        self.assertTrue(self.guard.available())
        self.elapsed=41
        self.assertFalse(self.guard.available())
        self.assertEqual(self.guard.reason,"owner_heartbeat_expired")

    def test_explicit_operator_stop_precedes_process_and_heartbeat_checks(self):
        (self.root/"stop.request").write_text("synthetic")
        control=WorkerControl(self.root,owner_pid=123,channel="uni",generation=0,
            reader=self.reader,clock=lambda:self.origin,process_check=self.process)
        with redirect_stdout(io.StringIO()):
            self.assertTrue(control())
        self.assertEqual(control.reason,"collection_stop_requested")
        self.process.assert_not_called()
        self.reader.assert_not_called()

    def test_native_parent_handle_observes_termination(self):
        if os.name!="nt":
            with controller_process(os.getpid()) as process:
                self.assertIsNone(process)  # Original strict policy off Windows.
            return
        script=str(Path(__file__).resolve())
        result=subprocess.run([sys.executable,"-B",script,"--synthetic-owner",str(self.root)],
                              capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        deadline=time.monotonic()+10
        receipt=self.root/"child-result.json"
        while not receipt.exists() and time.monotonic()<deadline:
            time.sleep(.05)
        self.assertTrue(receipt.exists(),"Synthetic worker did not report parent exit")
        # File is small, but it may have been created immediately before write.
        while time.monotonic()<deadline:
            try:
                proof=json.loads(receipt.read_text())
                break
            except (OSError,ValueError):
                time.sleep(.05)
        else:
            self.fail("Synthetic worker result unreadable")
        self.assertEqual(proof,dict(initial=None,after_exit="owner_process_exited"))


def synthetic_owner(root):
    # Child redirects both streams, so parent exit does not keep the invoking
    # test's captured pipes open. Child has its own bounded exit deadline.
    with (root/"child-output.txt").open("w") as out:
        child=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),
                                "--synthetic-child",str(root),str(os.getpid())],
                               stdin=subprocess.DEVNULL,stdout=out,stderr=out,close_fds=True)
    deadline=time.monotonic()+5
    while not (root/"child-ready").exists() and time.monotonic()<deadline:
        if child.poll() is not None:
            raise RuntimeError("Synthetic worker exited before verification")
        time.sleep(.05)
    if not (root/"child-ready").exists():
        child.terminate()
        child.wait(timeout=5)
        raise RuntimeError("Synthetic worker did not verify its live owner")
    # Normal process exit, no explicit stop file or inactive receipt.


def synthetic_child(root,pid):
    with ControllerProcess(pid) as process:
        initial=process.check()
        if initial is not None:
            raise RuntimeError(initial)
        (root/"child-ready").write_text("live original parent verified")
        deadline=time.monotonic()+8
        result=None
        while result is None and time.monotonic()<deadline:
            result=process.check()
            time.sleep(.02)
        temporary=root/"child-result.tmp"
        temporary.write_text(json.dumps(dict(initial=initial,after_exit=result)))
        temporary.replace(root/"child-result.json")


if __name__=="__main__":
    if sys.argv[1:2]==["--synthetic-owner"]:
        synthetic_owner(Path(sys.argv[2]))
    elif sys.argv[1:2]==["--synthetic-child"]:
        synthetic_child(Path(sys.argv[2]),int(sys.argv[3]))
    else:
        unittest.main()
