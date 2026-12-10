"""Synthetic next-session history preparation and independent post-close receipts."""
from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mb_market_data.daily_history import configure_next_history, next_history_deadline, prepare_next_history
from mb_market_data import daily_runtime as runtime
from mb_market_data.acquisition_health import atomic_json
from mb_market_data.opening_hierarchy import write_opening_proposal, load_opening_proposal
from mb_market_data.sampling_membership import SamplingHierarchyRevision
from mb_market_data.history_preparation import prepare_volume_history
from test_history_preparation import at, DAY2, TARGET, CALENDAR, Client, Response


class TestDailyHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.close = at(DAY2, 13, 0)
        self.instant = self.close + timedelta(minutes=1)
        self.state = self.root / "state"
        self.state.mkdir()
        self.plan = configure_next_history({
            "data_root": str(self.root), "state_root": str(self.state),
            "session_date": str(DAY2), "next_session": str(TARGET),
            "closes_at": self.close.isoformat(), "postclose_window_seconds": 900,
            "hot_seed_symbols": ["BBB", "OUTSIDE"],
        }, 2)
        self.opening = self.root / "output" / "daily_universe_production" / f"{TARGET}-from-{DAY2}" / "opening_hierarchy_r0.json"
        self.opening.parent.mkdir(parents=True)
        write_opening_proposal(self.opening, SamplingHierarchyRevision(
            session_date=TARGET, revision=0, effective_at=at(TARGET),
            uni_symbols=("AAA","BBB","CCC"), focus_symbols=(), hot_symbols=(), source="offline-history-test"))
        self.roster = {"status":"READY","membership_published":True,"opening_proposal":str(self.opening),
                       "opening_content_sha256":load_opening_proposal(self.opening).content_sha256}
        self.client = Client()
        self.updates = []

    def prepare(self, root, symbols, **kwargs):
        return prepare_volume_history(root, symbols, calendar_loader=lambda day: CALENDAR,
                                      sleep=lambda seconds: None, **kwargs)

    def run_history(self, **kwargs):
        kwargs.setdefault("clock", lambda: self.instant)
        kwargs.setdefault("stop_reason", lambda: None)
        kwargs.setdefault("progress", self.updates.append)
        kwargs.setdefault("prepare", self.prepare)
        return prepare_next_history(self.client, self.plan, self.roster, **kwargs)

    def test_opt_in_budget_and_original_roster_deadline(self):
        self.assertEqual(self.plan["postclose_window_seconds"], 900)
        self.assertEqual(next_history_deadline(self.plan), self.close+timedelta(minutes=45))
        for value in (False, 0, -1, 1001, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure_next_history(self.plan, value)

    def test_exact_next_roster_borrowed_client_and_bounded_requests(self):
        report = self.run_history()
        self.assertEqual([s for s, _ in self.client.calls], ["BBB","AAA"])
        self.assertEqual(self.client.closed, 0)
        self.assertEqual(report["target_session"], str(TARGET))
        self.assertEqual(report["requested_symbols"], 3)
        self.assertEqual(report["ready_symbols"], 2)
        self.assertEqual(report["application_price_history_attempts"], 2)
        self.assertEqual(report["result"], "INCOMPLETE")
        self.assertEqual(report["additional_password_prompts"], 0)
        self.assertTrue(report["used_existing_client"])
        self.assertEqual(self.updates[-1]["processed_symbols"], 3)
        self.assertEqual(self.updates[-1]["ready_symbols"], 2)
        self.assertNotIn("OUTSIDE", [r["symbol"] for r in report["rows"]])

    def test_resume_same_target_reuses_saved_evidence(self):
        self.run_history()
        self.client.calls.clear()
        report = self.run_history()
        self.assertEqual([s for s, _ in self.client.calls], ["CCC"])
        self.assertEqual(report["result"], "READY")
        self.assertEqual(report["ready_symbols"], 3)

    def test_unpublished_or_wrong_proposal_refused_before_fetch(self):
        for changed in ({"membership_published": False}, {"opening_proposal":str(self.root/"wrong.json")},
                        {"opening_content_sha256":"0"*64}):
            original = self.roster
            self.roster = dict(original, **changed)
            with self.assertRaises(ValueError):
                self.run_history()
            self.roster = original
        self.assertEqual(self.client.calls, [])

    def test_before_close_refused_and_deadline_stops_without_provider(self):
        self.instant = self.close - timedelta(seconds=1)
        with self.assertRaises(ValueError):
            self.run_history()
        self.instant = next_history_deadline(self.plan)
        report = self.run_history()
        self.assertEqual(report["stop_reason"], "DEADLINE")
        self.assertEqual(report["result"], "INCOMPLETE")
        self.assertEqual(self.client.calls, [])

    def test_backoff_or_owner_stop_preserves_progress(self):
        report = self.run_history(stop_reason=lambda: "PROVIDER_BACKOFF" if self.client.calls else None)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(report["stop_reason"], "PROVIDER_BACKOFF")
        self.assertEqual(report["ready_symbols"], 1)
        self.assertEqual(report["result"], "INCOMPLETE")

    def test_postclose_history_failure_does_not_replace_roster_receipt(self):
        with patch.object(runtime, "build_next_opening", return_value=self.roster), \
             patch.object(runtime, "prepare_next_history", side_effect=RuntimeError("private error text")):
            runtime._run_postclose(self.client, self.plan, root=self.state, owner_pid=123,
                                   stop=lambda:False, clock=lambda:self.instant)
        roster = runtime.read_json(self.state/"postclose-status.json")
        history = runtime.read_json(self.state/"next-history-status.json")
        self.assertEqual(roster["status"], "READY")
        self.assertTrue(roster["membership_published"])
        self.assertEqual(history["status"], "INCOMPLETE")
        self.assertNotIn("private error text", json.dumps(history))

    def test_postclose_success_publishes_roster_before_history_and_separate_report(self):
        def prepare(client, plan, result, **kwargs):
            self.assertEqual(runtime.read_json(self.state/"postclose-status.json")["status"], "READY")
            return self.run_history()
        with patch.object(runtime, "build_next_opening", return_value=self.roster), \
             patch.object(runtime, "prepare_next_history", side_effect=prepare):
            runtime._run_postclose(self.client, self.plan, root=self.state, owner_pid=123,
                                   stop=lambda:False, clock=lambda:self.instant)
        roster, history = runtime._postclose_receipts(self.state, Mock(pid=os.getpid()), 123)
        self.assertEqual(roster["status"], "READY")
        self.assertEqual(history["status"], "INCOMPLETE")
        self.assertEqual(history["ready_symbols"], 2)
        self.assertEqual(runtime.read_json(Path(history["report_path"]))["requested_symbols"], 3)
        self.assertEqual(runtime._postclose_receipts(self.state, Mock(pid=os.getpid()), 124), (None,None))
        self.assertEqual(runtime._postclose_receipts(self.state, Mock(pid=-1), 123), (None,None))

    def test_disabled_and_late_roster_do_not_prepare_history(self):
        disabled = {k:v for k,v in self.plan.items() if not k.startswith("next_history_")}
        with patch.object(runtime, "build_next_opening", return_value=self.roster), \
             patch.object(runtime, "prepare_next_history") as prepare:
            runtime._run_postclose(self.client, disabled, root=self.state, owner_pid=123,
                                   stop=lambda:False, clock=lambda:self.instant)
            prepare.assert_not_called()
            self.assertFalse((self.state/"next-history-status.json").exists())
            self.instant = self.close+timedelta(minutes=15)
            runtime._run_postclose(self.client, self.plan, root=self.state, owner_pid=123,
                                   stop=lambda:False, clock=lambda:self.instant)
            prepare.assert_not_called()
        self.assertEqual(runtime.read_json(self.state/"postclose-status.json")["status"], "READY")
        self.assertEqual(runtime.read_json(self.state/"next-history-status.json")["status"], "INCOMPLETE")

    def test_current_receipt_retained_across_transient_read_failure(self):
        roster = dict(self.roster, worker_pid=50, owner_pid=123)
        history = {"status":"RUNNING","worker_pid":50,"owner_pid":123,"ready_symbols":1}
        with patch.object(runtime, "read_json", side_effect=OSError("transient")):
            self.assertEqual(runtime._postclose_receipts(self.state, Mock(pid=50), 123,
                             previous=(roster,history)), (roster,history))
            self.assertEqual(runtime._postclose_receipts(self.state, Mock(pid=51), 123,
                             previous=(roster,history)), (None,None))

    def test_terminal_status_retains_ready_or_explicitly_marks_incomplete(self):
        self.assertEqual(runtime._history_final_status({"status":"READY","ready_symbols":3},
                         reason="timeout")["status"], "READY")
        partial = runtime._history_final_status({"status":"RUNNING","ready_symbols":2}, reason="timeout")
        self.assertEqual((partial["status"],partial["ready_symbols"]), ("INCOMPLETE",2))
        self.assertEqual(runtime._history_final_status(None, reason="timeout")["status"],"INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
