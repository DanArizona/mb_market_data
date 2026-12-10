"""Consolidated core regression gate; original production inventory is historical.

Run in closeout-qa from a separate candidate checkout. The accepted core
module list is preserved, plus the explicit late-start Nasdaq tests.
No network/provider access or credential input in the parent; existing
owned-child tests use their synthetic fixtures. No daily controller starts.
"""
from __future__ import annotations

import builtins
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest

from verify_offline import TESTS

ROOT = Path(__file__).resolve().parent
MODULES = [*TESTS, "test_nasdaq_startup_catchup", "test_nasdaq_startup_simulation"]
EXPECTED = 333


def denied(*args, **kwargs):
    raise AssertionError("No network or credential prompts during core verification")


def main():
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
    os.environ["PYTHONPATH"] = os.pathsep.join(sys.path[:2])
    output = ROOT / "output" / ("consolidation-core-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    output.mkdir(parents=True, exist_ok=False)
    os.environ["MB_MEMBERSHIP_PROOF"] = str(output / "membership-proof.json")
    report = {"result": "BLOCKED", "expected_tests": EXPECTED,
              "environment": sys.executable, "real_provider_calls": False,
              "production_changes": False, "source_inventory_verified": False,
              "source_inventory_note": "Original integration inventory remains unchanged; record candidate Git HEAD and tree instead."}
    try:
        def git(*args):
            return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()
        report["commit"] = git("rev-parse", "HEAD")
        report["tree"] = git("rev-parse", "HEAD^{tree}")
        if git("status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Tracked working tree must match the candidate commit")
        import exchange_calendars as xcals
        import mb_tools.schwab_secure  # dependency only; no authenticated client
        report["calendar"] = xcals.__version__
        socket.socket.connect = denied
        socket.socket.connect_ex = denied
        socket.create_connection = denied
        socket.getaddrinfo = denied
        getpass.getpass = denied
        builtins.input = denied
        suite = unittest.defaultTestLoader.loadTestsFromNames(MODULES)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        passed = result.wasSuccessful() and result.testsRun == EXPECTED and not result.skipped
        report.update(result="PASS" if passed else "FAIL", tests_run=result.testsRun,
                      failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped))
    except Exception as exc:
        report.update(error_type=type(exc).__name__, detail=str(exc))
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
