"""Offline late-start catch-up trial against saved session evidence.

The source journal and all original captures are read-only. Reconstruct the
membership prefix in a temporary database, invoke the actual catch-up selector
and shared writer, and assume successful equity validation only in the sandbox.
No provider client is constructed. This is not a historical replay of polling.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data import daily_membership as dm, daily_nasdaq_source as ns
from mb_market_data.daily_flow import ET, read_revision
from mb_market_data.nasdaq_halts import HaltFeed, build_url, parse_records
from mb_market_data.overlay_session_catalog import inspect_session
from mb_market_data.quote_observation_store import QuoteObservationStore
from mb_market_data.acquisition_health import atomic_json


def first_history(plan, root):
    day = date.fromisoformat(plan["session_date"])
    opening = dm.timestamp(plan["opens_at"])
    close = dm.timestamp(plan["closes_at"])
    binding = dm.read(root / "binding.json")
    if binding["opening_content_sha256"] != plan["opening_content_sha256"]:
        raise ValueError("Saved Nasdaq binding identity mismatch")
    cutoff = dm.timestamp(binding["eligible_since"])
    if not opening < cutoff < close:
        raise ValueError("Saved cutoff is not a late session startup")
    captures = []
    for path in sorted((root / "captures").glob("*.json")):
        saved = dm.read(path)
        if saved["mode"] != "HISTORICAL":
            continue
        received = dm.timestamp(saved["observed_at"])
        if cutoff <= received < close:
            captures.append((received, path, saved))
    if not captures:
        raise ValueError("No retained in-session historical capture")
    received, path, saved = min(captures, key=lambda row: (row[0], str(row[1])))
    if saved["url"] != build_url(day):
        raise ValueError("Saved historical request URL does not match session")
    raw = path.with_suffix(".xml").read_bytes()
    if hashlib.sha256(raw).hexdigest() != saved["raw_sha256"]:
        raise ValueError("Saved historical raw capture SHA-256 mismatch")
    records = tuple(parse_records(raw, retrieved_at_et=received.astimezone(ET),
                                  retrieval_mode="HISTORICAL"))
    if [asdict(record) for record in records] != saved["records"]:
        raise ValueError("Saved historical normalized rows differ from the raw capture")
    feed = HaltFeed(saved["url"], received.astimezone(ET), "HISTORICAL", day, raw, records)
    ns.validate_feed(feed)
    return cutoff, path, feed


def read_revisions(plan):
    """Use the native verifier on a read-only connection, not the live writer."""
    journal = Path(plan["journal"]).resolve()
    store = QuoteObservationStore(journal, session_date=date.fromisoformat(plan["session_date"]),
                                  schema_version=2)
    with closing(sqlite3.connect(journal.as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rows = db.execute("""SELECT * FROM sampling_membership_revision
            WHERE session_date=? ORDER BY revision""", (plan["session_date"],)).fetchall()
        revisions = tuple(store._membership_revision_from_row(db, row) for row in rows)
    if not revisions or revisions[0].content_sha256 != plan["opening_content_sha256"]:
        raise ValueError("Opening membership hash mismatch")
    if [r.revision for r in revisions] != list(range(len(revisions))):
        raise ValueError("Noncontiguous membership revisions")
    return revisions


def membership_level(revision, symbol):
    return next((channel for channel in ("hot", "focus", "uni")
                 if symbol in revision.symbols_for(channel)), "outside_uni")


def simulate(plan, cutoff, capture_path, feed, revisions):
    if plan.get("late_start") is not True or plan.get("automatic_nasdaq") is not True:
        raise ValueError("Simulation requires an explicitly late automatic-Nasdaq plan")
    observed = feed.retrieved_at_et.astimezone(ns.UTC)
    prefix = tuple(r for r in revisions if r.published_at is not None and r.published_at <= observed)
    if not prefix or prefix[-1].revision < 1:
        raise ValueError("Historical capture predates a usable membership baseline")
    if prefix != revisions[:len(prefix)]:
        raise ValueError("Noncontiguous membership publication history")
    baseline = prefix[-1]
    source_opening = Path(plan["opening_path"])
    if read_revision(source_opening).content_sha256 != revisions[0].content_sha256:
        raise ValueError("Saved opening proposal does not match journal")
    calls = []

    def assumed_identity(client, symbol, proof):
        if client is not None:
            raise AssertionError("Simulation must not construct a provider client")
        calls.append(symbol)
        atomic_json(proof, {"symbol":symbol, "simulated":True,
                            "assumption":"exact equity identity would be confirmed"})
        return True

    with tempfile.TemporaryDirectory(prefix="mb-nasdaq-catchup-") as folder:
        work = Path(folder)
        opening = work/"opening.json"
        opening.write_bytes(source_opening.read_bytes())
        state = work/"state"
        nasdaq = state/"nasdaq"
        nasdaq.mkdir(parents=True)
        (state/"membership"/"inbox").mkdir(parents=True)
        local_capture = nasdaq/"historical_capture.json"
        atomic_json(local_capture, {"source_capture":str(capture_path),
                    "observed_at":observed.isoformat(), "records":[asdict(r) for r in feed.records],
                    "raw_sha256":hashlib.sha256(feed.raw_xml).hexdigest()})
        local = {key:plan[key] for key in ("session_date","opens_at","closes_at",
                 "opening_content_sha256","membership_control","late_start","automatic_nasdaq")}
        local.update(opening_path=str(opening), journal=str(work/"simulation.sqlite3"),
                     state_root=str(state), membership_max_hot=plan.get("membership_max_hot",40),
                     membership_max_extra=plan.get("membership_max_extra",40),
                     membership_effective_lead_seconds=plan.get("membership_effective_lead_seconds",3))
        store = QuoteObservationStore(local["journal"],
                      session_date=date.fromisoformat(local["session_date"]), schema_version=2)
        store.initialize()
        for revision in prefix:
            with patch("mb_market_data.quote_observation_store._utc_now",return_value=revision.published_at):
                store.record_membership_revision(replace(revision,published_at=None))
        engine = dm.MembershipWriter(local,None,clock=lambda:observed,validate=assumed_identity)
        if engine.revision.content_sha256 != baseline.content_sha256:
            raise ValueError("Reconstructed membership baseline hash mismatch")
        ns.submit_catchup(local,feed,owner_pid=1,eligible_since=cutoff,root=nasdaq,
                          capture_file=local_capture)
        saved = dm.read(nasdaq/ns.CATCHUP_FILE)
        results = []
        # Simulate only the catch-up lane, not concurrent new episodes/manual
        # requests or latency. Use actual shared writer rules in candidate order.
        with patch("mb_market_data.quote_observation_store._utc_now",return_value=observed):
            for row in saved["candidates"]:
                command = dm.read(state/"membership"/"inbox"/(row["id"]+".json"))
                try:
                    result = engine.apply(command)
                except dm.Rejected as error:
                    result = {"status":"REJECTED","message":str(error)}
                current = dm.latest_revision(local)
                if not set(current.hot_symbols)<=set(current.focus_symbols)<=set(current.uni_symbols):
                    raise AssertionError("Simulation violated nested membership")
                symbol = row["symbol"]
                actual = next((r for r in revisions if symbol in r.hot_symbols),None)
                results.append({"symbol":symbol,
                    "latest_pre_start_halt_et":dm.timestamp(row["halted_at"]).astimezone(ET).isoformat(),
                    "baseline_level":membership_level(baseline,symbol),
                    "simulated_status":result["status"],
                    "detail":result.get("message"),
                    "requires_assumed_identity":symbol in calls,
                    "actual_first_hot_effective_et":actual.effective_at.astimezone(ET).isoformat() if actual else None})
        final = dm.latest_revision(local)
        before = {channel:len(baseline.symbols_for(channel)) for channel in ("uni","focus","hot")}
        after = {channel:len(final.symbols_for(channel)) for channel in ("uni","focus","hot")}
        return {"session_date":plan["session_date"],
                "mode":"OFFLINE_COUNTERFACTUAL_CATCHUP_ONLY",
                "source_cutoff_et":cutoff.astimezone(ET).isoformat(),
                "first_saved_history_received_et":observed.astimezone(ET).isoformat(),
                "history_capture":str(capture_path),
                "history_records":len(feed.records),
                "baseline_revision":baseline.revision,
                "baseline_counts":before,"projected_counts":after,
                "max_hot":local["membership_max_hot"],"max_extra":local["membership_max_extra"],
                "candidate_count":len(results),
                "outcome_counts":dict(Counter(r["simulated_status"] for r in results)),
                "identity_validations_assumed":calls,
                "candidates_never_actually_hot":[r["symbol"] for r in results if r["actual_first_hot_effective_et"] is None],
                "candidates":results,"real_provider_calls":0,"production_changes":False,
                "limitations":["First saved historical receipt may be later than a history-first startup would have been.",
                    "Only catch-up commands are simulated; subsequent concurrent requests and real latency are excluded.",
                    "New identity checks are assumed successful, not verified with a provider.",
                    "PUBLISHED_PENDING_EFFECTIVE is a temporary-journal simulation, not a real admission."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root",type=Path,required=True)
    parser.add_argument("--session-date",type=date.fromisoformat,required=True)
    args = parser.parse_args(argv)
    matched = inspect_session(args.market_data_root,args.session_date)
    if matched.controller_phase_saved not in ("FINISHED","FINISHED_WITH_FINDINGS"):
        raise ValueError("Use only a completed saved session")
    plan = dm.read(matched.plan_path)
    cutoff,path,feed = first_history(plan,Path(matched.plan_path).parent/"nasdaq")
    revisions = read_revisions(plan)
    print(json.dumps(simulate(plan,cutoff,path,feed,revisions),indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"OFFLINE SIMULATION FAILED: {type(error).__name__}: {error}",file=sys.stderr)
        raise SystemExit(1)
