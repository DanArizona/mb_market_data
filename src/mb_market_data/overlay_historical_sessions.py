"""Completed-session calendar and atomic local Historical workspace changes.

Only immutable dated data are read. The existing controller for one journal
remains independent; a replacement is fully prepared before publication.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import partial
import json
from pathlib import Path
from threading import RLock
from typing import Callable

from .indicator_session import load_indicator_history_reader, load_indicator_session_bounds
from .observation_overlay import ObservationOverlayProjector
from .overlay_historical_evidence import HistoricalEvidenceReader, _symbol
from .overlay_historical_service import HistoricalSelectionBridge, HistoricalServiceChannel
from .overlay_indexed_selection import IndexedOverlaySymbolSelection
from .overlay_information import polling_sections
from .overlay_session_catalog import catalog_sessions, inspect_session
from .polling_health_status import read_health_status
from .quote_dashboard_replay import QuoteDashboardReplayController, DashboardReplayStatus
from .quote_journal_replay import QuoteJournalReplayReader

FINISHED = ("FINISHED","FINISHED_WITH_FINDINGS")


def finished_calendar(root, *, now=None):
    """Available dates are validated saved completed plans, not inferred weekdays."""
    current = now or datetime.now(timezone.utc)
    if current.utcoffset() is None:
        raise ValueError("Calendar cutoff must be timezone-aware")
    sessions,rejected = catalog_sessions(root)
    accepted=[]
    for session in sessions:
        day=date.fromisoformat(session.session_date)
        bounds=load_indicator_session_bounds(session.journal_path,day)
        if day.weekday()>=5 or session.controller_phase_saved not in FINISHED:
            rejected[str(day)]="Not a completed trading session"
        elif bounds is None or bounds[1]>current:
            rejected[str(day)]="Missing or not-yet-completed session schedule"
        else:
            accepted.append(str(day))
    return tuple(sorted(accepted)),rejected


def disabled_days(days):
    """Disable every missing date between the first and last accepted session."""
    if not days:
        raise ValueError("No selectable historical session dates")
    valid=set(days)
    lo,hi=date.fromisoformat(min(valid)),date.fromisoformat(max(valid))
    return [(lo+timedelta(days=i)).isoformat()
            for i in range((hi-lo).days+1)
            if (lo+timedelta(days=i)).isoformat() not in valid]


def choose_symbol(revisions, preferred, close):
    """Retain a symbol that occurred in this journal; otherwise use final roster."""
    preferred=_symbol(preferred)
    effective=tuple(r for r in revisions if r.effective_at<=close)
    if not effective:
        raise ValueError("Historical session has no effective membership")
    if any(preferred in r.uni_symbols for r in effective):
        return preferred
    latest=effective[-1]
    for roster in (latest.hot_symbols,latest.focus_symbols,latest.uni_symbols):
        if roster:
            return sorted(roster)[0]
    raise ValueError("Historical session has no selectable final member")


@dataclass(frozen=True)
class HistoricalSessionContext:
    day: date
    controller: QuoteDashboardReplayController
    bounds: tuple
    information: Callable
    baseline: Callable | None
    health: Callable
    refresh: Callable | None = None


def load_historical_context(data_root,evidence_root,day,preferred,viewer_rows,
                            *, enable_acquisition=False):
    """Build one complete candidate from the actual matched dated sources."""
    day=date.fromisoformat(str(day))
    session=inspect_session(data_root,day)
    bounds=load_indicator_session_bounds(session.journal_path,day)
    if (day.weekday()>=5 or session.controller_phase_saved not in FINISHED
            or bounds is None or bounds[1]>datetime.now(timezone.utc)):
        raise ValueError("Historical date is not a matched completed session")
    opens,closes=bounds
    journal=Path(session.journal_path)
    reader=QuoteJournalReplayReader(journal)
    if reader.session_date!=day:
        raise ValueError("Historical journal date mismatch")
    plan=json.loads(Path(session.plan_path).read_text(encoding="utf-8"))
    evidence=HistoricalEvidenceReader(evidence_root,session_date=day,opens=opens,closes=closes,
        daily_events_path=session.nasdaq_events_path,market_data_root=data_root,
        live_ohlcv_root=plan.get("overlay_ohlcv_evidence_root"))
    selected=choose_symbol(reader.store.membership_revisions_in_effective_order(),preferred,closes)
    poll_seconds=reader.poll_seconds_by_run()

    def make(symbol):
        item=evidence.for_symbol(symbol)
        return ObservationOverlayProjector(cache=item.cache,symbol=symbol,session_date=day,
            poll_seconds_by_run=poll_seconds,halt_intervals=item.daily_intervals,
            historical_halt_intervals=item.completed_intervals,
            historical_halt_anchors=item.anchors,historical_close_et=closes,
            historical_evidence_note=item.note)

    controller=QuoteDashboardReplayController(timeline=reader.timeline(),event_factory=reader.events,
        overlay_projector_factory=partial(make,selected),symbol_projector_factory=make,
        indexed_symbol_projector_factory=IndexedOverlaySymbolSelection(reader,make),
        overlay_end_at_utc=closes)
    controller.finish()
    refresh=None
    if enable_acquisition:
        channel=HistoricalServiceChannel(evidence_root,data_root,day)
        refresh=partial(HistoricalSelectionBridge(channel).tick,controller)
    return HistoricalSessionContext(day,controller,bounds,
        lambda:[("Overlay",viewer_rows),*polling_sections(journal,day)],
        load_indicator_history_reader(journal,day),
        partial(read_health_status,Path(data_root)/"output"/"polling_health"/str(day),
                journal=journal,session_date=day),refresh)


class HistoricalSessionSwitcher:
    """Single local workspace; atomic replacement and a request serialization lock."""
    def __init__(self,initial,days,loader):
        self.lock=RLock()
        self.current=initial
        self.days=tuple(sorted(set(days)))
        if str(initial.day) not in self.days:
            raise ValueError("Initial session must be in the completed calendar")
        self.loader=loader
        self.generation=0

    def __getattr__(self,name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.current.controller,name)

    @property
    def key(self):
        return {"date":str(self.current.day),"generation":self.generation}

    def adjacent(self,direction):
        index=self.days.index(str(self.current.day))+direction
        return self.days[index] if 0<=index<len(self.days) else None

    def switch(self,value):
        with self.lock:
            if not isinstance(value,str) or value not in self.days:
                raise ValueError("Date is not an available completed session")
            old=self.current.controller.snapshot()
            if value==str(self.current.day):
                return False,"Session already loaded."
            if old.observation_overlay is None:
                raise ValueError("No selected historical chart")
            preferred=old.observation_overlay.symbol
            candidate=self.loader(date.fromisoformat(value),preferred)
            snapshot=candidate.controller.snapshot()
            selected=snapshot.observation_overlay
            if (str(candidate.day)!=value or snapshot.state.session_date!=candidate.day
                    or selected is None or selected.session_date!=candidate.day
                    or snapshot.status!=DashboardReplayStatus.COMPLETE):
                raise ValueError("Candidate historical session identity or completion mismatch")
            candidate.controller.set_speed(old.speed)
            self.current=candidate
            self.generation+=1
            message=f"Loaded {value} · {selected.symbol} · session close."
            if preferred!=selected.symbol:
                message+=f" {preferred} unavailable; selected {selected.symbol}."
            return True,message

    def information(self):
        return self.current.information()

    def baseline(self,symbol,day):
        if day!=self.current.day or self.current.baseline is None:
            return None
        return self.current.baseline(symbol,day)

    def health(self):
        return self.current.health()

    def refresh(self):
        if self.current.refresh is None:
            return False,"Historical acquisition disabled; saved evidence only."
        return self.current.refresh()
