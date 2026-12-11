"""Offline verification for the experimental historical Overlay workspace layout.

The integration source inventory is intentionally not asserted: it fingerprints
the original pre-workspace integration and must remain an immutable provenance
record. This runner verifies the new source's behavior, not baseline identity.
"""

from __future__ import annotations

import builtins
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import socket
import sys
import unittest


ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]


def denied(*_args, **_kwargs):
    raise AssertionError("No provider, external network, or credentials in Overlay tests")


def main() -> int:
    try:
        import dash
        import plotly
    except ImportError as exc:
        print("Overlay dependencies missing:", exc.name)
        print("Use the existing dashing environment on MasterBot.")
        return 2

    socket.socket.connect = denied
    socket.socket.connect_ex = denied
    socket.create_connection = denied
    socket.getaddrinfo = denied
    getpass.getpass = denied
    builtins.input = denied

    output = ROOT / "output" / (
        "overlay-workspace-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    )
    output.mkdir(parents=True)
    os.environ["MB_OVERLAY_PREVIEW"] = str(output / "synthetic-overlay-preview.html")
    modules = [
        "test_observation_overlay",
        "test_observation_overlay_view",
        "test_overlay_halts",
        "test_overlay_historical_evidence",
        "test_overlay_historical_discovery",
        "test_historical_overlay_acquisition",
        "test_historical_overlay_service",
        "test_overlay_historical_sessions",
        "test_daily_overlay_render",
        "test_quote_dashboard",
        "test_overlay_information",
        "test_quote_dashboard_replay",
        "test_overlay_indexed_selection",
        "test_membership_browser",
        "test_overlay_session_catalog",
        "test_overlay_live_attachment",
        "test_overlay_live_tail",
        "test_overlay_live_ohlcv",
        "test_overlay_live_halts",
        "test_daily_membership.FeedTests",
        "test_overlay_ohlcv_schedule",
        "test_overlay_ohlcv_worker",
        "test_live_ohlcv_one_shot_preflight",
        "test_daily_viewer_lifecycle",
        "test_overlay_operator_controls",
        "test_volume_indicators",
        "test_indicator_dashboard",
        "test_indicator_session",
        "test_saved_indicator_viewer",
        "test_history_stats",
        "test_history_preparation",
        "test_relative_volume_indicator",
        "test_quote_volume_indicators",
        "test_quote_daily_coverage",
        "test_quote_counter_decrease_diagnostic",
        "test_price_range_indicators",
        "test_overnight_indicators",
        "test_daily_history",
        "test_daily_admission_history",
        "test_incremental_quote_engine",
        "test_cumulative_candle_volume",
        "test_cumulative_candle_reference",
        "test_indicator_series_store",
        "test_overlay_stored_indicators",
        "test_indicator_live_series",
        "test_indicator_live_candle_series",
        "test_live_candle_worker",
        "test_historical_halt_anchor_probe",
        "test_historical_halt_batch_probe",
        "test_massive_minute_adapter",
        "test_normalized_history",
        "test_massive_rest_pilot",
        "test_massive_history_pilot",
        "test_mixed_indicator_series",
    ]
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    expected_tests = 664
    passed = result.wasSuccessful() and result.testsRun == expected_tests and not result.skipped
    report = {
        "result": "PASS" if passed else "FAIL",
        "tests_run": result.testsRun,
        "expected_tests": expected_tests,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "dash": dash.__version__,
        "plotly": plotly.__version__,
        "real_provider_calls": False,
        "production_changes": False,
        "source_inventory_verified": False,
        "source_inventory_note": "Original integration fingerprint is preserved; changed workspace source is not byte-identical to that checkpoint.",
        "desktop_visual_verified": False,
        "synthetic_preview": str(output / "synthetic-overlay-preview.html"),
        "environment": sys.executable,
    }
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
