"""Read the saved daily session bounds for an indicator viewer.

This optional adapter never guesses a close from the last quote or candle and
does not require exchange_calendars in the Dash environment. A missing or invalid
plan leaves indicators unavailable; it does not prevent ordinary chart replay.
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")


def load_indicator_session_bounds(
    database: str | Path, session_date: date,
) -> tuple[datetime, datetime] | None:
    """Return matched plan open/close, or None without altering any evidence.

    Daily journals live in output/quote_observation_journal.../DATE.sqlite3;
    their controller plan lives in output/daily_session/DATE/plan.json. Only
    the exact dated journal named by that plan may use its session boundaries.
    """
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
