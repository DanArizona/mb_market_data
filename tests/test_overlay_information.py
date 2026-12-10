"""Offline provenance tests for the Overlay Information panel."""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from mb_market_data.overlay_information import (
    NOT_RECORDED, copy_information, overlay_rows, polling_sections, recorded_command,
)


class InformationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.day = date(2026, 12, 4)
        self.root = Path(self.temp.name)
        self.db = self.root / "output" / ("quote_observation_journal_v2_api_opening_" + str(self.day)) / (str(self.day) + ".sqlite3")
        self.db.parent.mkdir(parents=True)
        # Connection context manages transactions; closing releases the Windows file handle.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                PRAGMA user_version=2;
                CREATE TABLE store_identity(singleton INTEGER, schema_version INTEGER, session_date TEXT, membership_contract TEXT);
                CREATE TABLE poll_run(run_id TEXT, started_at_utc TEXT, software_version TEXT, host TEXT, command_json TEXT, configuration_json TEXT);
            """)
            db.execute("INSERT INTO store_identity VALUES(1,2,?,?)", (str(self.day), "nested-uni-focus-hot-v1"))
            for i, channel in enumerate(("uni", "focus", "hot", "hot")):
                db.execute("INSERT INTO poll_run VALUES(?,?,?,?,?,?)", (
                    f"run-{i}", f"2026-12-04T14:30:0{i}+00:00",
                    "0.1.0.dev0+git.123456789abc.dirty", "RECORDED-HOST",
                    json.dumps(["probe.py", "--watchlist-kind", channel, "--password", "must-not-copy"]),
                    json.dumps({"watchlist_kind": channel, "cadence_profile": "interleaved-v1",
                                "poll_seconds": [0, 30], "batch_size": 400, "secret": "must-not-copy"}),
                ))

    def test_polling_reads_all_runs_and_never_infers_environment(self):
        before = self.db.read_bytes()
        sections = polling_sections(self.db, self.day)
        runs = [(title, dict(rows)) for title, rows in sections if title.startswith("Polling run:")]
        self.assertEqual([title for title, _ in runs], ["Polling run: UNI", "Polling run: FOCUS", "Polling run: HOT", "Polling run: HOT"])
        self.assertEqual(runs[0][1]["Polling host"], "RECORDED-HOST")
        self.assertEqual(runs[0][1]["Git commit (recorded)"], "123456789abc")
        self.assertEqual(runs[0][1]["Python environment"], NOT_RECORDED)
        self.assertEqual(runs[0][1]["Git branch / HEAD"], NOT_RECORDED)
        self.assertEqual(runs[0][1]["Working tree"], "Dirty tracked files recorded")
        self.assertNotIn("must-not-copy", copy_information(sections))
        self.assertEqual(self.db.read_bytes(), before)

    def test_plan_is_identity_validated(self):
        folder = self.root / "output" / "daily_session" / str(self.day)
        folder.mkdir(parents=True)
        plan = {"session_date": str(self.day), "contract": "one-unlock-daily-flow-v1",
                "journal": str(self.db), "data_root": str(self.root), "state_root": str(folder),
                "cadence_profile": "interleaved-v1", "channels": ["uni", "focus", "hot"],
                "hot_seed_symbols": ["MSFT", "NVDA"], "membership_control": "daily-membership-v1",
                "automatic_nasdaq": True}
        (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        rows = dict(dict(polling_sections(self.db, self.day))["Polling controller"])
        self.assertEqual(rows["Cadence profile"], "interleaved-v1")
        self.assertEqual(rows["Opening Hot symbols"], '["MSFT", "NVDA"]')
        self.assertEqual(rows["Membership control contract"], "daily-membership-v1")
        self.assertEqual(rows["Automatic Nasdaq halts enabled"], "Yes")
        self.assertEqual(rows["Original controller launch command"], NOT_RECORDED)
        plan["session_date"] = "2026-12-03"
        (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        rows = dict(dict(polling_sections(self.db, self.day))["Polling controller"])
        self.assertEqual(rows["Saved controller plan"], NOT_RECORDED)

    def test_polling_runs_follow_channel_order_and_keep_restarts(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            # HOT started before FOCUS in this saved journal.
            db.execute("UPDATE poll_run SET started_at_utc=? WHERE run_id='run-2'",
                       ("2026-12-04T14:29:59+00:00",))
        runs = [(title, dict(rows)["Run ID"]) for title, rows in polling_sections(self.db, self.day)
                if title.startswith("Polling run:")]
        self.assertEqual(runs, [("Polling run: UNI", "run-0"), ("Polling run: FOCUS", "run-1"),
                                ("Polling run: HOT", "run-2"), ("Polling run: HOT", "run-3")])

    def test_wrong_date_never_attributes_runs(self):
        sections = polling_sections(self.db, date(2026, 12, 3))
        self.assertFalse(any(title.startswith("Polling run:") for title, _ in sections))

    def test_missing_database_does_not_create_it(self):
        path = self.root / "missing.sqlite3"
        sections = polling_sections(path, self.day)
        self.assertFalse(path.exists())
        self.assertIn("Unavailable", copy_information(sections))

    def test_overlay_identity_is_separate_and_detached_head_visible(self):
        with patch("mb_market_data.overlay_information._git", side_effect=["abc123", None, ""]):
            rows = dict(overlay_rows(self.root, ["python", "-u", "-B", "dashboard.py", "--port", "8054"]))
        self.assertEqual(rows["Git commit"], "abc123")
        self.assertEqual(rows["Git branch / HEAD"], "Detached HEAD")
        self.assertEqual(rows["Working tree (at launch)"], "Clean")
        self.assertIn("-u -B", rows["Effective Overlay command"])

    def test_invalid_or_sensitive_recorded_argv(self):
        self.assertEqual(recorded_command("not json"), NOT_RECORDED)
        self.assertEqual(recorded_command('{"password":"x"}'), NOT_RECORDED)
        text = recorded_command(json.dumps(["probe.py", "--token=secret-value", "--password", "other-value", "--port", "8054"]))
        self.assertNotIn("secret-value", text)
        self.assertNotIn("other-value", text)
        self.assertIn("8054", text)

    def test_copy_keeps_order_and_distinct_sections(self):
        sections = [("Session", [("Date", "2026-12-04")]), ("Overlay", [("Commit", "abc")])]
        self.assertEqual(copy_information(sections), "Session\nDate: 2026-12-04\n\nOverlay\nCommit: abc")
