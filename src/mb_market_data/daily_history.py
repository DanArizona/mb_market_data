"""Optional bounded next-session history preparation after the real r0 handoff.

This is not a polling service. It consumes the already-published opening
proposal, uses the post-close owner's existing authenticated client, and
never changes a membership revision or a quote journal.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from .history_preparation import prepare_volume_history
from .opening_hierarchy import load_opening_proposal
from .observation_overlay import ET

MAX_REQUESTS = 1000
HISTORY_WINDOW_SECONDS = 45 * 60
REQUEST_SPACING_SECONDS = 1.0


def configure_next_history(plan: dict, max_requests: int) -> dict:
    """Explicit opt-in, with no effect on the original r0 deadline."""
    if type(max_requests) is not int or not 1 <= max_requests <= MAX_REQUESTS:
        raise ValueError("Next-history request limit must be in 1..1000")
    return dict(plan, next_history_max_requests=max_requests,
                next_history_window_seconds=HISTORY_WINDOW_SECONDS)


def next_history_deadline(plan: dict) -> datetime:
    return datetime.fromisoformat(plan["closes_at"]) + timedelta(
        seconds=plan["next_history_window_seconds"]
    )


def prepare_next_history(
    client, plan: dict, opening_result: dict, *,
    clock: Callable[[], datetime],
    stop_reason: Callable[[], str | None],
    progress: Callable[[dict], None],
    prepare=prepare_volume_history,
) -> dict:
    """Reuse the existing bounded preparation for the exact published next Uni.

    The deadline is absolute (exchange close + 45 minutes), not an extension
    of the opening-roster deadline. No retry loop or credential prompt.
    """
    limit = plan["next_history_max_requests"]
    if (type(limit) is not int or not 1 <= limit <= MAX_REQUESTS
            or plan["next_history_window_seconds"] != HISTORY_WINDOW_SECONDS):
        raise ValueError("Invalid next-history plan")
    day, target = date.fromisoformat(plan["session_date"]), date.fromisoformat(plan["next_session"])
    closes = datetime.fromisoformat(plan["closes_at"])
    deadline = next_history_deadline(plan)
    instant = clock()
    if instant.astimezone(ET).date() != day or instant < closes:
        raise ValueError("Next-history preparation requires the same source date after its close")
    if opening_result.get("status") != "READY" or opening_result.get("membership_published") is not True:
        raise ValueError("Next opening roster must already be published")
    root = Path(plan["data_root"]).resolve()
    expected = root / "output" / "daily_universe_production" / f"{target}-from-{day}" / "opening_hierarchy_r0.json"
    if Path(opening_result["opening_proposal"]).resolve() != expected:
        raise ValueError("Unexpected next opening proposal path")
    opening = load_opening_proposal(expected)
    if (opening.session_date != target or opening.revision != 0 or not opening.uni_symbols
            or opening.content_sha256 != opening_result.get("opening_content_sha256")):
        raise ValueError("Unexpected next opening proposal identity or published content hash")
    # Existing test seeds get first use of a pilot budget only if in the next
    # Uni. No extra symbols; all others follow the published roster order.
    members = tuple(opening.uni_symbols)
    priority = tuple(s for s in plan.get("hot_seed_symbols", ()) if s in members)
    symbols = tuple(dict.fromkeys((*priority, *members)))
    identity = {
        "target_session": str(target), "opening_content_sha256": opening.content_sha256,
        "requested_symbols": len(symbols), "max_requests": limit,
        "deadline_et": deadline.isoformat(),
    }
    halted = None

    def cancelled():
        nonlocal halted
        if halted is None:
            halted = stop_reason()
            if halted is None and clock() >= deadline:
                halted = "DEADLINE"
        return halted is not None

    def publish(update):
        progress(dict(identity, status="RUNNING", **{
            key: value for key, value in update.items() if key not in identity
        }))

    publish({"processed_symbols": 0, "ready_symbols": 0,
             "application_price_history_attempts": 0})
    if cancelled():
        return dict(identity, result="INCOMPLETE", processed_symbols=0, ready_symbols=0,
                    application_price_history_attempts=0, stopped=True,
                    stop_reason=halted, rows=[], additional_password_prompts=0,
                    used_existing_client=True)
    report = prepare(
        root, symbols, target_session=target, fetch_missing=True,
        max_requests=limit, request_spacing_seconds=REQUEST_SPACING_SECONDS,
        client_factory=lambda: client, close_client=False, now_factory=clock,
        stop_requested=cancelled, progress=publish,
    )
    return dict(report, **{k: v for k, v in identity.items() if k not in report},
                stop_reason=halted, additional_password_prompts=0, used_existing_client=True)
