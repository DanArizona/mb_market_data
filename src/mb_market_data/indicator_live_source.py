"""Bounded, read-only source snapshots for the independent indicator pilot.

The existing journal has completion times, not an exact commit sequence.
Use a delayed causal cutoff and verify the entire processed header prefix
against each coherent SQLite snapshot. A late commit behind that prefix is
a finding requiring a stop, never silently omitted or backdated.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import sqlite3

from .indicator_series_store import _us
from .quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent
from .quote_observation_store import QuoteObservationStore, _parse_utc, _utc_text
from .sampling_membership import SAMPLING_HIERARCHY_CONTRACT


class LiveSourceChanged(RuntimeError):
    pass


def event_identity(event):
    identity = event.revision if isinstance(event, MembershipRevisionEvent) else event.acquisition
    return event.event_id, _us(event.available_at_utc), identity.content_sha256


@dataclass(frozen=True, slots=True)
class CommittedBatch:
    events: tuple
    eligible_events: int
    committed_events: int
    poll_seconds_by_run: dict


class CommittedIndicatorSource:
    def __init__(self, path, *, session_date, opening_sha256):
        self.path = Path(path).resolve()
        self.day = session_date
        self.opening_sha256 = opening_sha256
        self.store = QuoteObservationStore(self.path, session_date=session_date, schema_version=2)

    def read(self, *, cutoff, prefix, limit=16):
        if type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError("Read batch size must be in 1..64")
        stamp = _utc_text(cutoff, "cutoff")
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True, timeout=.5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if (db.execute("PRAGMA user_version").fetchone()[0] != 2
                    or tuple(db.execute("SELECT schema_version,session_date,membership_contract "
                                        "FROM store_identity WHERE singleton=1").fetchone() or ())
                    != (2,str(self.day),SAMPLING_HIERARCHY_CONTRACT)):
                raise LiveSourceChanged("Source journal identity changed")
            opening = db.execute("SELECT content_sha256 FROM sampling_membership_revision WHERE revision=0").fetchone()
            if opening is None or opening[0] != self.opening_sha256:
                raise LiveSourceChanged("Opening hierarchy differs from matched plan")
            headers = []
            for revision, when, digest in db.execute(
                    "SELECT revision,effective_at_utc,content_sha256 FROM sampling_membership_revision"):
                eid = f"membership_revision:{self.day}:r{revision}"
                headers.append(((when,0,"hierarchy",revision,eid), digest, revision))
            for aid, when, channel, digest in db.execute(
                    "SELECT acquisition_id,completed_at_utc,channel,content_sha256 FROM quote_acquisition"):
                eid = f"quote_acquisition:{aid}"
                headers.append(((when,1,channel,0,eid),digest,aid))
            headers.sort(key=lambda h:h[0])
            # All source event timestamps use the journal's canonical UTC format.
            eligible = [h for h in headers if h[0][0] <= stamp]
            identities = [(k[4],_us(_parse_utc(k[0])),digest) for k,digest,_ in eligible[:len(prefix)]]
            if identities != list(prefix):
                raise LiveSourceChanged("Committed source prefix changed (late event, missing event, or clock reversal)")
            cadence = {}
            for run, raw in db.execute("SELECT run_id,configuration_json FROM poll_run"):
                cfg = json.loads(raw)
                if not isinstance(cfg,dict):
                    raise LiveSourceChanged("Invalid stored poll configuration")
                seconds = cfg.get("poll_seconds")
                if seconds is not None:
                    if (not isinstance(seconds,list) or not seconds
                            or any(type(s) is not int or not 0<=s<60 for s in seconds)
                            or seconds!=sorted(set(seconds))):
                        raise LiveSourceChanged("Invalid stored poll cadence")
                    cadence[run] = tuple(seconds)
            result = []
            for key,digest,identifier in eligible[len(prefix):len(prefix)+limit]:
                if key[1] == 0:
                    row = db.execute("SELECT * FROM sampling_membership_revision WHERE revision=?",
                                     (identifier,)).fetchone()
                    event = MembershipRevisionEvent(self.store._membership_revision_from_row(db,row))
                else:
                    row = db.execute("SELECT * FROM quote_acquisition WHERE acquisition_id=?",
                                     (identifier,)).fetchone()
                    acquisition = self.store._stored_acquisition(row)
                    rows = db.execute(
                        "SELECT o.*,a.channel,a.channel_revision,a.scheduled_at_utc "
                        "FROM quote_observation o JOIN quote_acquisition a USING(acquisition_id) "
                        "WHERE o.acquisition_id=? ORDER BY o.ordinal",(identifier,)).fetchall()
                    event = QuoteAcquisitionEvent(acquisition,tuple(self.store._stored_observation(r) for r in rows))
                if event_identity(event)!=(key[4],_us(_parse_utc(key[0])),digest):
                    raise LiveSourceChanged("Source event differs from its committed header")
                result.append(event)
            db.rollback()
        return CommittedBatch(tuple(result),len(eligible),len(headers),cadence)
