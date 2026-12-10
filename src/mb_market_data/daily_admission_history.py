"""Optional observer of effective Uni admissions; no quote or membership writes.

Prepare today's dated reference for active symbols outside opening r0.
Reserve each provider attempt durably before issuing it, so an interruption
or failed call cannot silently restore the session's request budget.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from .acquisition_health import atomic_json, operation_lock
from .history_preparation import load_history_calendar, normalize_history_symbols, prepare_volume_history
from .opening_hierarchy import load_opening_proposal
from .quote_observation_store import QuoteObservationStore, QuoteObservationStoreError

UTC = timezone.utc
ROLE = "admission-history"
CONTRACT = "admission-history-v1"
REQUEST_SPACING = timedelta(seconds=60)
CLOSE_MARGIN = timedelta(seconds=60)
MAX_REQUESTS = 40
TICK_SECONDS = 5
HALT_REASONS = (None, "AUTHORIZATION_UNAVAILABLE", "PROVIDER_BACKOFF",
                "PROVIDER_FAILURE", "LEDGER_UNAVAILABLE")


def configure_admission_history(plan, max_requests):
    if not plan.get("membership_control"):
        raise ValueError("Admission history requires enabled shared membership controls")
    if type(max_requests) is not int or not 1 <= max_requests <= MAX_REQUESTS:
        raise ValueError("Admission history request limit must be in 1..40")
    return dict(plan, admission_history_max_requests=max_requests)


def cutoff(plan):
    return datetime.fromisoformat(plan["closes_at"]) - CLOSE_MARGIN


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Aware admission-history clock required")
    return value.astimezone(UTC)


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def effective_revision(plan, at):
    """Verify a complete committed hierarchy effective now using read-only SQL."""
    path = Path(plan["journal"]).resolve()
    stamp = _aware(at).isoformat(timespec="microseconds").replace("+00:00", "Z")
    store = QuoteObservationStore(path, session_date=date.fromisoformat(plan["session_date"]), schema_version=2)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.5)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        opening = connection.execute(
            "SELECT content_sha256 FROM sampling_membership_revision WHERE session_date=? AND revision=0",
            (plan["session_date"],)).fetchone()
        if opening is None or opening["content_sha256"] != plan["opening_content_sha256"]:
            raise ValueError("Committed opening hierarchy differs from the plan")
        row = connection.execute(
            "SELECT * FROM sampling_membership_revision WHERE session_date=? "
            "AND effective_at_utc<=? AND published_at_utc<=? "
            "ORDER BY effective_at_utc DESC,revision DESC LIMIT 1",
            (plan["session_date"], stamp, stamp)).fetchone()
        return store._membership_revision_from_row(connection,row) if row is not None else None


def polling_available(plan, owner_pid, at):
    """Conservative gate, not a guarantee of spare provider capacity."""
    try:
        status = _read(Path(plan["state_root"])/"status.json")
        age = (_aware(at)-_aware(datetime.fromisoformat(status["at"]))).total_seconds()
        if (status.get("pid") != owner_pid or status.get("session_date") != plan["session_date"]
                or status.get("final_status") or not 0 <= age <= 15
                or status.get("phase") not in ("COLLECTING","COLLECTING_DEGRADED")):
            return False
        health = status["health"]
        if health.get("journal_read") != "OK":
            return False
        for channel in plan.get("channels", ("uni","focus","hot")):
            worker = status["workers"][channel]
            row = health["channels"][channel]
            if (worker.get("exit_code") is not None or row.get("state") != "RUNNING"
                    or worker.get("pid") not in row.get("candidate_pids", ())
                    or row.get("latest_outcomes",{}).get("request_error",0)):
                return False
            # Empty channels may have committed skips, not API results.
            if row.get("current_members") != 0 and worker.get("api_state") != "AVAILABLE":
                return False
            if worker.get("api_state") in ("AUTHORIZATION_REQUIRED","RATE_LIMIT_BACKOFF","TRANSIENT_ERROR"):
                return False
        return True
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return False


class AdmissionHistory:
    """Single-owner tick service with a persistent per-session ledger."""

    def __init__(self, plan, *, owner_pid, client_factory, stop, clock,
                 health=polling_available, revision_reader=effective_revision,
                 calendar_loader=load_history_calendar, prepare=prepare_volume_history):
        self.plan, self.owner_pid = plan, owner_pid
        self.factory, self.stop, self.clock = client_factory, stop, clock
        self.health, self.revision_reader, self.prepare = health, revision_reader, prepare
        self.client = None
        self.day = date.fromisoformat(plan["session_date"])
        self.opens = _aware(datetime.fromisoformat(plan["opens_at"]))
        self.end = _aware(cutoff(plan))
        self.limit = plan["admission_history_max_requests"]
        configure_admission_history(plan,self.limit)
        self.root = Path(plan["state_root"])/ROLE
        self.ledger_path = self.root/"ledger.json"
        opening = load_opening_proposal(plan["opening_path"])
        if (opening.session_date != self.day or opening.content_sha256 != plan["opening_content_sha256"]
                or opening.effective_at != self.opens):
            raise ValueError("Opening proposal identity mismatch")
        self.opening = set(opening.uni_symbols)
        self.calendar = calendar_loader(self.day)
        identity = {"contract":CONTRACT, "session_date":str(self.day),
                    "opening_content_sha256":opening.content_sha256,"max_requests":self.limit}
        self.ledger = _read(self.ledger_path) if self.ledger_path.exists() else dict(identity,rows={},halt_reason=None)
        if (not isinstance(self.ledger,dict) or any(self.ledger.get(k)!=v for k,v in identity.items())
                or not isinstance(self.ledger.get("rows"),dict)
                or self.ledger.get("halt_reason") not in HALT_REASONS):
            raise ValueError("Admission history ledger identity or shape invalid")
        for symbol,row in self.ledger["rows"].items():
            if (normalize_history_symbols((symbol,))!=(symbol,) or symbol in self.opening
                    or not isinstance(row,dict) or row.get("state") not in ("RESERVED","READY","INCOMPLETE")
                    or type(row.get("revision")) is not int or row["revision"]<1
                    or type(row.get("application_attempts",0)) is not int
                    or not 0<=row.get("application_attempts",0)<=1):
                raise ValueError("Admission history ledger row invalid")
            if row.get("state")=="RESERVED" or row.get("application_attempts",0):
                if not row.get("reserved_at_utc"):
                    raise ValueError("Unstamped provider reservation")
            if "reserved_at_utc" in row:
                stamp = _aware(datetime.fromisoformat(row["reserved_at_utc"]))
                if not self.opens <= stamp < self.end:
                    raise ValueError("Admission history reservation outside session window")
        stamps = sorted(self.reservations())
        if len(stamps)>self.limit or any(b-a<REQUEST_SPACING for a,b in zip(stamps,stamps[1:])):
            raise ValueError("Admission history ledger exceeds authorized budget or pace")

    def reservations(self):
        return tuple(_aware(datetime.fromisoformat(r["reserved_at_utc"]))
                     for r in self.ledger["rows"].values() if "reserved_at_utc" in r)

    def save(self):
        atomic_json(self.ledger_path,self.ledger)

    def finish_reason(self):
        if self.stop():
            return "OWNER_STOP"
        if _aware(self.clock()) >= self.end:
            return "CLOSE_CUTOFF"
        return self.ledger["halt_reason"]

    def report(self,state,*,pending=(),symbol=None,revision=None,reason=None):
        rows = self.ledger["rows"]
        return {"role":ROLE,"state":state,"pid":os.getpid(),"owner_pid":self.owner_pid,
                "session_date":str(self.day),"at":self.clock().isoformat(),
                "max_requests":self.limit,"request_reservations":len(self.reservations()),
                "confirmed_application_calls":sum(r.get("application_attempts",0) for r in rows.values()),
                "sdk_transport_attempts":"not_measured",
                "ready_symbols":sum(r["state"]=="READY" for r in rows.values()),
                "incomplete_symbols":sum(r["state"]!="READY" for r in rows.values()),
                "pending_symbols":list(pending),"symbol":symbol,"revision":revision,
                "reason":reason,"ledger_path":str(self.ledger_path)}

    def tick(self):
        at = _aware(self.clock())
        reason = self.finish_reason()
        if reason:
            return self.report("STOPPED",reason=reason)
        if at < self.opens:
            return self.report("WAITING_FOR_OPEN")
        if not self.health(self.plan,self.owner_pid,at):
            return self.report("WAITING_FOR_POLLING")
        try:
            revision = self.revision_reader(self.plan,at)
        except (OSError,ValueError,sqlite3.Error,QuoteObservationStoreError):
            return self.report("WAITING_FOR_MEMBERSHIP")
        if revision is None:
            return self.report("WAITING_FOR_MEMBERSHIP")
        rows = self.ledger["rows"]
        extras = set(revision.uni_symbols)-self.opening-set(rows)
        hot,focus = set(revision.hot_symbols),set(revision.focus_symbols)
        pending = sorted(extras,key=lambda s:(0 if s in hot else 1 if s in focus else 2,s))
        if not pending:
            return self.report("WAITING_FOR_ADMISSION",revision=revision.revision)
        reservations = self.reservations()
        fetch = len(reservations)<self.limit
        if fetch and reservations and at < max(reservations)+REQUEST_SPACING:
            return self.report("WAITING_FOR_SPACING",pending=pending,revision=revision.revision)
        symbol = pending[0]
        cancelled = False
        called = False

        def may_continue():
            nonlocal cancelled
            if cancelled:
                return False
            instant = _aware(self.clock())
            if self.finish_reason() or not self.opens<=instant<self.end or not self.health(self.plan,self.owner_pid,instant):
                cancelled = True
                return False
            try:
                latest = self.revision_reader(self.plan,instant)
            except (OSError,ValueError,sqlite3.Error,QuoteObservationStoreError):
                latest = None
            if latest is None or symbol not in latest.uni_symbols:
                cancelled = True
            return not cancelled

        worker = self

        class ReservedClient:
            def price_history(self, requested, **kwargs):
                nonlocal called
                if requested != symbol or not may_continue():
                    raise InterruptedError("Admission history request no longer eligible")
                instant = _aware(worker.clock())
                existing = worker.reservations()
                if (not worker.opens<=instant<worker.end or len(existing)>=worker.limit
                        or (existing and instant<max(existing)+REQUEST_SPACING)):
                    raise RuntimeError("Admission history reservation window unavailable")
                rows[symbol] = {"state":"RESERVED","revision":revision.revision,
                                "reserved_at_utc":instant.isoformat()}
                try:
                    worker.save()
                except Exception:
                    worker.ledger["halt_reason"]="LEDGER_UNAVAILABLE"
                    raise
                # Recheck after the durable write too. A cancelled reservation
                # remains charged, even if it never reaches the provider.
                if not may_continue():
                    raise InterruptedError("Admission history stopped after reservation")
                called = True
                try:
                    response = worker.client.price_history(requested,**kwargs)
                except Exception:
                    worker.ledger["halt_reason"]="PROVIDER_FAILURE"
                    worker.save()
                    raise
                code = getattr(response,"status_code",None)
                if code in (401,403):
                    worker.ledger["halt_reason"]="AUTHORIZATION_UNAVAILABLE"
                elif code==429:
                    worker.ledger["halt_reason"]="PROVIDER_BACKOFF"
                if worker.ledger["halt_reason"]:
                    worker.save()
                return response

        def factory():
            if self.client is None:
                try:
                    self.client = self.factory()
                    if self.client is None:
                        raise ValueError("No authenticated client")
                except Exception:
                    self.ledger["halt_reason"]="AUTHORIZATION_UNAVAILABLE"
                    raise
            return ReservedClient()

        result = self.prepare(
            self.plan["data_root"], (symbol,), target_session=self.day,
            fetch_missing=fetch, max_requests=1 if fetch else 0,
            request_spacing_seconds=0, client_factory=factory, close_client=False,
            calendar_loader=lambda day:self.calendar, now_factory=self.clock,
            stop_requested=lambda:not may_continue(),
        )
        if (cancelled or result.get("stopped")) and symbol not in rows and not self.ledger["halt_reason"]:
            return self.report("DEFERRED",pending=pending,symbol=symbol,revision=revision.revision)
        row = result["rows"][0] if result.get("rows") else {}
        # Persist outcome, even for local-only work or a failed acquisition.
        # A RESERVED row left by a crash is never attempted automatically again.
        prior = rows.get(symbol,{})
        state = "READY" if result.get("result")=="READY" else "INCOMPLETE"
        rows[symbol] = dict(prior,state=state,revision=revision.revision,
            application_attempts=int(called),
            acquisition=row.get("acquisition","not_completed"),
            reference_status=row.get("status","unavailable"),
            available_boundaries=row.get("available_boundaries"),
            expected_boundaries=row.get("expected_boundaries"),
            missing_history_sessions=row.get("missing_history_sessions",[]))
        self.save()
        return self.report(state,pending=pending[1:],symbol=symbol,revision=revision.revision,
                           reason=self.ledger["halt_reason"] or ("REQUEST_LIMIT" if not fetch and state!="READY" else None))

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


def owned_admission_history(plan, *, owner_pid, client_factory, stop, clock, sleep=time.sleep):
    """Controller child; failure never aborts collectors or membership publication."""
    root = Path(plan["state_root"])/ROLE
    key = ROLE+":"+str(Path(plan["journal"]).resolve()).casefold()
    with operation_lock(key):
        worker = None
        try:
            worker = AdmissionHistory(plan,owner_pid=owner_pid,client_factory=client_factory,stop=stop,clock=clock)
            while True:
                status = worker.tick()
                atomic_json(root/"status.json",status)
                if status["state"]=="STOPPED":
                    return 0
                sleep(TICK_SECONDS)
        except Exception as error:
            atomic_json(root/"status.json",{"role":ROLE,"state":"UNAVAILABLE","pid":os.getpid(),
                "owner_pid":owner_pid,"session_date":plan["session_date"],"at":clock().isoformat(),
                "error_type":type(error).__name__,"detail":"Optional preparation stopped; existing data retained"})
            print("ADMISSION HISTORY UNAVAILABLE:",type(error).__name__,flush=True)
            return 2
        finally:
            if worker is not None:
                worker.close()
