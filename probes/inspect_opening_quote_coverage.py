"""Read-only inventory of provisional opening quote-counter references.

Uses the hierarchy effective at the regular open, the saved selection snapshot,
and the first valid real-time counter observation received within 30 seconds
of the open. Five seconds is an exploratory near-open cutoff, not a certified
market-data timestamp tolerance or an accepted indicator definition.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3

from inspect_quote_volume_basis import (
    aware, count, opening_quotes, provider_time, show_time,
    inspect_session, ET,
)


def opening_rows(journal, day, opening):
    with closing(sqlite3.connect(Path(journal).resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=2.0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rev = db.execute(
            "SELECT revision, effective_at_utc FROM sampling_membership_revision "
            "WHERE session_date=? AND julianday(effective_at_utc)<=julianday(?) "
            "ORDER BY revision DESC LIMIT 1",
            (str(day), opening.isoformat()),
        ).fetchone()
        if rev is None:
            raise ValueError("No membership revision effective at the regular open")
        members = {tier: set() for tier in ("uni", "focus", "hot")}
        for row in db.execute(
            "SELECT channel,symbol FROM sampling_channel_member "
            "WHERE session_date=? AND revision=?",
            (str(day), rev["revision"]),
        ):
            members[row["channel"]].add(row["symbol"])
        if not members["hot"] <= members["focus"] <= members["uni"] or not members["uni"]:
            raise ValueError("Opening hierarchy is empty or not nested")
        rows = [dict(r) for r in db.execute("""
            SELECT o.symbol, a.channel, a.acquisition_id, a.completed_at_utc,
                   a.scheduled_at_utc, o.status, o.realtime,
                   o.response_received_at_utc, o.quote_total_volume,
                   o.quote_time_ms, o.quote_trade_time_ms,
                   o.regular_market_trade_time_ms, o.quote_security_status
            FROM quote_acquisition AS a JOIN quote_observation AS o
              ON o.acquisition_id=a.acquisition_id
            WHERE a.session_date=?
              AND julianday(a.scheduled_at_utc)>=julianday(?)
              AND julianday(a.scheduled_at_utc)<julianday(?)
            ORDER BY a.scheduled_at_utc, a.acquisition_id
        """, (str(day), opening.isoformat(), (opening + timedelta(seconds=30)).isoformat()))]
    return dict(rev), members, rows


def classify(row, opening):
    if row is None:
        return "no_valid_Q_first_30s"
    received = aware(row["response_received_at_utc"])
    if received > opening + timedelta(seconds=5):
        return "first_valid_Q_after_5s"
    qt = provider_time(row["quote_time_ms"])
    tt = provider_time(row["quote_trade_time_ms"])
    rt = provider_time(row["regular_market_trade_time_ms"])
    if rt is not None and rt >= opening:
        return "regular_trade_at_or_after_open"
    if qt is None or tt is None or rt is None:
        return "missing_provider_timestamps"
    if qt > received or tt > received or rt > received:
        return "provider_timestamp_after_receipt"
    if qt >= opening or tt >= opening:
        return "quote_or_trade_at_or_after_open"
    if qt.astimezone(ET).date() != opening.astimezone(ET).date():
        return "prior_date_quote"
    if tt.astimezone(ET).date() != opening.astimezone(ET).date():
        return "same_day_quote_prior_date_trade"
    return "preopen_same_day_quote_and_trade"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", type=Path, required=True)
    parser.add_argument("--session-date", type=date.fromisoformat, required=True)
    args = parser.parse_args(argv)
    root, day = args.market_data_root.resolve(), args.session_date
    session = inspect_session(root, day)
    plan = json.loads(Path(session.plan_path).read_text(encoding="utf-8"))
    opening = aware(plan["opens_at"]).astimezone(ET)
    rev, members, rows = opening_rows(session.journal_path, day, opening)
    pre = opening_quotes(root, plan, day)
    # Selection samples are useful diagnostics, not exact 09:30 references.
    pre = {s: p for s, p in pre.items() if p["realtime"] is True and p["q"] is not None}
    valid = []
    for row in rows:
        if (row["symbol"] not in members["uni"] or row["status"] != "quote"
                or row["realtime"] != 1 or count(row["quote_total_volume"]) is None
                or not row["response_received_at_utc"]):
            continue
        received = aware(row["response_received_at_utc"])
        if not opening <= received < opening + timedelta(seconds=30):
            continue
        valid.append(row)
    valid.sort(key=lambda r: (aware(r["response_received_at_utc"]), r["acquisition_id"]))
    first = {}
    for row in valid:
        first.setdefault(row["symbol"], row)
    categories = {s: classify(first.get(s), opening) for s in members["uni"]}
    print("OPENING QUOTE REFERENCE COVERAGE (diagnostic; ET)")
    print("OPENING_REVISION:", rev["revision"], "EFFECTIVE:", rev["effective_at_utc"])
    print("OPENING_MEMBERS:", {tier: len(names) for tier, names in members.items()})
    print("09:25_SELECTION_REALTIME_Q:", len(set(pre) & members["uni"]))
    print("FIRST_30S_REALTIME_Q:", len(first))
    print("CATEGORIES:", dict(sorted(Counter(categories.values()).items())))
    for tier in ("focus", "hot"):
        print(tier.upper() + "_CATEGORIES:", dict(sorted(Counter(categories[s] for s in members[tier]).items())))
    for category in sorted(set(categories.values())):
        names = sorted(s for s, kind in categories.items() if kind == category)
        print("EXAMPLES", category + ":", " ".join(names[:6]))
    for symbol in ("MSFT", "INTC", "NVDA", "AEHL", "AKTX"):
        if symbol not in members["uni"]:
            print(symbol, "NOT_IN_OPENING_UNI")
            continue
        row = first.get(symbol)
        if row is None:
            print(symbol, categories[symbol])
            continue
        p = pre.get(symbol)
        q = count(row["quote_total_volume"])
        print(symbol, categories[symbol], "channel=" + row["channel"],
              "receipt=" + show_time(row["response_received_at_utc"], day),
              "Q=" + str(q), "Q_0925=" + str(p["q"] if p else None),
              "Q_delta_0925=" + str(q - p["q"] if p else None),
              "qt=" + show_time(provider_time(row["quote_time_ms"]), day),
              "trade=" + show_time(provider_time(row["quote_trade_time_ms"]), day),
              "regtrade=" + show_time(provider_time(row["regular_market_trade_time_ms"]), day))
    print("END: Provisional coverage only; no provider requests or journal writes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
