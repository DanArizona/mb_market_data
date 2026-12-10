"""Read the saved daily session bounds for an indicator viewer.

This optional adapter never guesses a close from the last quote or candle and
does not require exchange_calendars in the Dash environment. A missing or invalid
plan leaves indicators unavailable; it does not prevent ordinary chart replay.
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
from typing import Callable, TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .history_stats import PreparedBaseline


ET = ZoneInfo("America/New_York")


def _matched_plan(
    database: str | Path, session_date: date,
) -> dict | None:
    """Read only the daily plan naming this exact dated journal."""
    journal = Path(database).expanduser().resolve()
    plan_path = journal.parent.parent / "daily_session" / str(session_date) / "plan.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        if not isinstance(plan, dict):
            return None
        if (plan.get("contract") != "one-unlock-daily-flow-v1"
                or plan.get("session_date") != str(session_date)):
            return None
        saved_journal = plan.get("journal")
        if not isinstance(saved_journal, str) or not saved_journal.strip():
            return None
        if Path(saved_journal).expanduser().resolve() != journal:
            return None
        return plan
    except (OSError, UnicodeError, ValueError, TypeError):
        return None


def load_indicator_session_bounds(
    database: str | Path, session_date: date,
) -> tuple[datetime, datetime] | None:
    """Return matched plan open/close, or None without altering any evidence.

    Daily journals live in output/quote_observation_journal.../DATE.sqlite3;
    their controller plan lives in output/daily_session/DATE/plan.json. Only
    the exact dated journal named by that plan may use its session boundaries.
    """
    plan = _matched_plan(database, session_date)
    if plan is None:
        return None
    try:
        bounds = tuple(datetime.fromisoformat(plan[key]) for key in ("opens_at", "closes_at"))
        if any(value.utcoffset() is None for value in bounds):
            return None
        start, end = (value.astimezone(ET) for value in bounds)
        if start.date() != session_date or end.date() != session_date or start >= end:
            return None
        if any(value.second or value.microsecond or value.minute % 5 for value in (start, end)):
            return None
        return start, end
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def load_indicator_history_reader(
    database: str | Path, session_date: date,
) -> Callable[[str, date], PreparedBaseline | None] | None:
    """Return a local read-only lookup under the matched plan's data root.

    Constructing the reader does not create a history directory or database.
    Missing history remains missing; the viewer never starts a provider request.
    """
    plan = _matched_plan(database, session_date)
    if plan is None or load_indicator_session_bounds(database, session_date) is None:
        return None
    data_root = plan.get("data_root")
    if not isinstance(data_root, str) or not data_root.strip():
        return None
    root = Path(data_root).expanduser().resolve()
    journal = Path(database).expanduser().resolve()
    if root / "output" != journal.parent.parent:
        return None
    from .history_stats import HistoryStore
    return HistoryStore(root).lookup
