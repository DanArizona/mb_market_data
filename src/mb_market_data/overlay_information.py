"""Read-only Information panel provenance for the Overlay.

Never infer historical polling identity from the viewer's current installation.
Only recorded, nonsecret fields are exposed. Missing evidence is not an error.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys

from .overlay_session_catalog import inspect_session

NOT_RECORDED = "Not recorded"
Rows = list[tuple[str, str]]
Sections = list[tuple[str, Rows]]

# Only fields actually written by the polling probe/daily controller.
RUN_FIELDS = (
    ("watchlist_kind", "Channel"),
    ("cadence_profile", "Cadence profile"),
    ("poll_seconds", "Scheduled seconds in each minute"),
    ("poll_window_start_et", "Window start (ET)"),
    ("poll_window_end_et", "Window end (ET)"),
    ("batch_size", "Batch size"),
    ("fields", "Quote fields"),
    ("membership_source", "Membership source"),
    ("watchlist_revision", "Startup revision"),
    ("symbol_count", "Startup symbol count"),
    ("probe", "Probe"),
)
PLAN_FIELDS = (
    ("contract", "Plan contract"),
    ("method", "Selection method"),
    ("cadence_profile", "Cadence profile"),
    ("channels", "Configured channels"),
    ("hot_activated", "Hot activated"),
    ("hot_seed_symbols", "Opening Hot symbols"),
    ("opens_at", "Opens (ET)"),
    ("closes_at", "Closes (ET)"),
    ("snapshot_at", "Selection snapshot (ET)"),
    ("selection_deadline", "Selection deadline (ET)"),
    ("focus_limit", "Focus limit"),
    ("batch_size", "Batch size"),
    ("independent_monitor", "Independent monitor"),
    ("membership_control", "Membership control contract"),
    ("automatic_nasdaq", "Automatic Nasdaq halts enabled"),
    ("overlay_ohlcv_enabled", "Overlay OHLCV enabled"),
    ("admission_history_max_requests", "Admission history request cap"),
    ("next_history_max_requests", "Next-session history request cap"),
)
SECRET_OPTION = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[-_]?key|authorization|credential)"
)


def display(value) -> str:
    if value is None or value == "":
        return NOT_RECORDED
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _object(raw: str) -> dict:
    try:
        result = json.loads(raw)
        return result if isinstance(result, dict) else {}
    except (TypeError, ValueError):
        return {}


def _format_argv(args: list[str] | tuple[str, ...]) -> str:
    if not args:
        return NOT_RECORDED
    safe = []
    redact_next = False
    for item in args:
        if redact_next and not item.startswith("--"):
            safe.append("[redacted]")
            continue
        redact_next = False
        if item.startswith("-") and SECRET_OPTION.search(item.split("=", 1)[0]):
            flag, separator, _ = item.partition("=")
            safe.append(flag + "=[redacted]" if separator else flag)
            redact_next = not separator
        else:
            safe.append(item)
    # Recorded worker paths are often Windows paths even if the viewer runs elsewhere.
    windows = os.name == "nt" or any(re.match(r"^[A-Za-z]:\\", arg) for arg in safe)
    return subprocess.list2cmdline(safe) if windows else shlex.join(safe)


def recorded_command(raw: str) -> str:
    try:
        args = json.loads(raw)
    except (ValueError, TypeError):
        return NOT_RECORDED
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return NOT_RECORDED
    return _format_argv(args)


def _git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True,
            check=False, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def overlay_rows(root: Path, argv: list[str] | None = None) -> Rows:
    """Capture the running viewer, once, not the collector."""
    try:
        package = version("mb-market-data")
    except PackageNotFoundError:
        package = "source-tree"
    commit = _git(root, "rev-parse", "--verify", "HEAD")
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD") if commit else None
    status = _git(root, "status", "--porcelain", "--untracked-files=normal") if commit else None
    command = argv if argv is not None else getattr(sys, "orig_argv", [sys.executable, *sys.argv])
    return [
        ("Python environment", display(os.environ.get("CONDA_DEFAULT_ENV") or sys.prefix)),
        ("Python executable", display(sys.executable)),
        ("Package version", package),
        ("Git branch / HEAD", display(branch or ("Detached HEAD" if commit else None))),
        ("Git commit", display(commit)),
        ("Working tree (at launch)", NOT_RECORDED if status is None else ("Dirty" if status else "Clean")),
        ("Effective Overlay command", _format_argv(command)),
    ]


def _run_rows(raw: tuple) -> Rows:
    run_id, started, software, host, command, raw_config = raw
    config = _object(raw_config)
    match = re.fullmatch(r"(.+)\+git\.([0-9a-fA-F]{7,40})(\.dirty)?", software or "")
    rows = [
        ("Run ID", display(run_id)),
        ("Started (UTC)", display(started)),
        ("Polling host", display(host)),
        ("Recorded software identity", display(software)),
        ("Package version", display(match.group(1) if match else software)),
        ("Git commit (recorded)", display(match.group(2) if match else None)),
        ("Git branch / HEAD", NOT_RECORDED),
        ("Working tree", "Dirty tracked files recorded" if match and match.group(3)
         else ("No dirty marker recorded" if match else NOT_RECORDED)),
        ("Python environment", NOT_RECORDED),
        ("Python executable", NOT_RECORDED),
        ("Recorded worker command (argv)", recorded_command(command)),
    ]
    rows.extend((label, display(config.get(key))) for key, label in RUN_FIELDS)
    return rows


def polling_sections(database: Path, session_date: date) -> Sections:
    """Read the selected journal and only its identity-validated saved plan."""
    database = Path(database).resolve()
    sections: Sections = []
    run_rows = []
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            identity = db.execute("SELECT session_date FROM store_identity WHERE singleton=1").fetchone()
            if identity != (str(session_date),):
                raise ValueError("Journal date mismatch")
            run_rows = db.execute(
                "SELECT run_id, started_at_utc, software_version, host, command_json, "
                "configuration_json FROM poll_run ORDER BY started_at_utc, run_id"
            ).fetchall()
    except (OSError, ValueError, sqlite3.Error):
        sections.append(("Polling evidence", [("Journal runs", "Unavailable (saved journal not readable or identity mismatch)")]))
    else:
        sections.append(("Polling evidence", [("Recorded polling runs", str(len(run_rows))),
                                              ("Source", "Selected session journal; not current installed software")]))
    plan_rows: Rows = [("Original controller launch command", NOT_RECORDED)]
    try:
        matched = inspect_session(database.parent.parent.parent, session_date)
        if Path(matched.journal_path).resolve() != database:
            raise ValueError("Journal path mismatch")
        plan = _object(Path(matched.plan_path).read_text(encoding="utf-8"))
        if plan.get("session_date") != str(session_date) or Path(plan.get("journal", "")).resolve() != database:
            raise ValueError("Plan identity mismatch")
    except (OSError, ValueError, TypeError):
        plan_rows.append(("Saved controller plan", NOT_RECORDED))
    else:
        plan_rows.extend([
            ("Saved controller plan", display(matched.plan_path)),
            ("Saved controller phase (not liveness)", display(matched.controller_phase_saved)),
            ("Saved status timestamp", display(matched.status_saved_at)),
        ])
        plan_rows.extend((label, display(plan.get(key))) for key, label in PLAN_FIELDS)
    sections.append(("Polling controller", plan_rows))
    # Present the hierarchy in operator order, retaining chronological order
    # within each channel (including restarts). Unknown channels follow HOT.
    channel_order = {"uni": 0, "focus": 1, "hot": 2}
    run_rows.sort(key=lambda raw: channel_order.get(str(_object(raw[-1]).get("watchlist_kind")).lower(), 3))
    for raw in run_rows:
        channel = _object(raw[-1]).get("watchlist_kind")
        sections.append((f"Polling run: {channel.upper() if isinstance(channel, str) else 'Unknown channel'}", _run_rows(raw)))
    return sections


def copy_information(sections: Sections) -> str:
    return "\n\n".join(
        "\n".join([heading, *(f"{label}: {value}" for label, value in rows)])
        for heading, rows in sections
    )
