"""Read-only attachment of completed, explicitly selected indicator generations.

Bind to an exact saved journal/plan and dated schedule. Never mix sessions or
rolling-window configurations, acquire evidence, or silently recalculate a
missing stored value. Completed generation identity is verified once at attach;
a bounded in-process series cache supports inexpensive historical seeks.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from copy import deepcopy
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
import sqlite3
from threading import RLock

from .indicator_core import INDICATOR_DEFINITIONS
from .indicator_candle_series import (
    APPLICATION_ID as CANDLE_ID, CandleSeriesReader, verify_candle_generation,
)
from .indicator_series_store import (
    APPLICATION_ID as QUOTE_ID, IndicatorSeriesReader, configuration as quote_configuration,
    verify_generation, _us,
)
from .incremental_quote_engine import INITIAL_TARGETS, VOLUME_TARGETS, RAW_TARGET, NORMALIZED_TARGET
from .indicator_session import load_indicator_session_bounds
from .observation_overlay import ET, sha256_file

TARGET_ORDER = (
    NORMALIZED_TARGET, *VOLUME_TARGETS, *INITIAL_TARGETS[2:], RAW_TARGET,
)


def matched_source_identity(journal, day, bounds):
    journal = Path(journal).resolve()
    if bounds is None or load_indicator_session_bounds(journal,day) != tuple(bounds):
        raise ValueError("Stored indicator attachment requires the exact matched daily plan and schedule")
    plan = journal.parent.parent/"daily_session"/str(day)/"plan.json"
    hashes = {"plan":sha256_file(plan),"journal":sha256_file(journal)}
    wal = journal.with_name(journal.name+"-wal")
    if wal.exists() and wal.stat().st_size:
        hashes["journal_wal"] = sha256_file(wal)
    return {"journal_path":str(journal),"sha256":hashes}


def _file_identity(path):
    st = path.stat()
    return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns


@dataclass(frozen=True,slots=True)
class StoredSeriesWindow:
    target: str
    source_kind: str | None
    reference_policy: str | None
    points: tuple
    predecessor: object | None
    reason: str = ""

    @property
    def latest(self):
        return self.points[-1] if self.points else self.predecessor


@dataclass(frozen=True,slots=True)
class _Attachment:
    reader: object
    config: dict
    kind: str
    generation: str
    identity: tuple


class StoredIndicatorCatalog:
    """Historical completed generations only; at most one of each store kind.

    Attach with an explicit list of paths. A different displayed date yields
    no stored values; it does not search for or substitute another generation.
    Read full immutable selected series once, then bisect by evaluation time.
    Bound the cache by series count. No source DB writes, provider or GUI I/O.
    """
    def __init__(self, paths, *, journal, session_date, bounds, cache_series=12):
        if type(cache_series) is not int or cache_series < 1:
            raise ValueError("Positive stored series cache limit required")
        self.day = session_date
        self.bounds = tuple(bounds) if bounds is not None else None
        self.source = matched_source_identity(journal,session_date,self.bounds)
        self._lock = RLock()
        self._cache_limit = cache_series
        self._cache = OrderedDict()
        self._attachments = {}
        self._targets = {}
        for raw in paths:
            self._attach(Path(raw).resolve())
        if not self._attachments:
            raise ValueError("Select at least one completed indicator database")
        if matched_source_identity(journal,session_date,self.bounds) != self.source:
            raise ValueError("Source journal or plan changed during attachment")

    def _attach(self,path):
        before = _file_identity(path)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            db.execute("PRAGMA query_only=ON")
            application_id = db.execute("PRAGMA application_id").fetchone()[0]
        if application_id == CANDLE_ID:
            reader,kind = CandleSeriesReader(path),"candle"
            allowed = VOLUME_TARGETS
        elif application_id == QUOTE_ID:
            reader,kind = IndicatorSeriesReader(path),"quote"
            allowed = INITIAL_TARGETS
        else:
            raise ValueError("Only completed offline quote or candle indicator generations can be attached")
        if kind in self._attachments:
            raise ValueError("Select at most one completed generation of each store kind")
        config = reader.metadata["configuration"]
        if (config["session_date"] != str(self.day)
                or config["opening_us"] != _us(self.bounds[0])
                or config["closing_us"] != _us(self.bounds[1])):
            raise ValueError("Stored indicator session or schedule differs from displayed journal")
        identity = config["source_identity"]
        if (Path(identity.get("journal_path","")).resolve() != Path(self.source["journal_path"])
                or identity.get("sha256") != self.source["sha256"]):
            raise ValueError("Stored indicator source journal or plan identity differs")
        if kind == "quote":
            expected = quote_configuration(
                session_date=self.day,session_open=self.bounds[0],session_close=self.bounds[1],
                rolling_seconds=config["rolling_seconds"],
                active_targets=tuple(t["definition_id"] for t in config["targets"]),
                source_identity=identity,implementation_identity=config["implementation_identity"],
                symbols=config.get("symbols"),
            )
            if config != expected:
                raise ValueError("Unsupported stored quote configuration")
        mixed = identity.get("massive_inputs")
        for other in self._attachments.values():
            prior = other.config["source_identity"].get("massive_inputs")
            if (mixed is not None or prior is not None) and mixed != prior:
                raise ValueError("Mixed-provider generations must use the same pinned Massive inputs")
        targets = tuple(t["definition_id"] for t in config["targets"])
        if not targets or len(set(targets)) != len(targets) or any(t not in allowed for t in targets):
            raise ValueError("Unsupported stored indicator targets")
        summary = verify_candle_generation(path) if kind == "candle" else verify_generation(path)
        after = _file_identity(path)
        if before != after:
            raise ValueError("Indicator database changed during attachment")
        attachment = _Attachment(reader,config,kind,summary["generation_sha256"],after)
        self._attachments[kind] = attachment
        self._targets.update({t:attachment for t in targets})

    def massive_inputs_for(self, symbol, session_date):
        """Return matched mixed-provider identity only for its selected symbol/date."""
        if session_date != self.day:
            return None
        for attached in self._attachments.values():
            identity = attached.config["source_identity"].get("massive_inputs")
            if identity is not None and identity.get("symbol") == symbol:
                return deepcopy(identity)
        return None

    def require_massive_chart_input(self, snapshot):
        """Bind chart evidence to BOTH complete stored generation identities."""
        if set(self._attachments) != {"quote", "candle"}:
            raise ValueError("Massive chart requires both mixed indicator databases")
        for attached in self._attachments.values():
            if attached.config.get("symbols") != [snapshot.symbol]:
                raise ValueError("Massive chart and selected indicator symbols differ")
        identity = self.massive_inputs_for(snapshot.symbol, snapshot.session_date)
        expected = {"quote_provider":"Schwab", "candle_provider":snapshot.basis.provider,
                    "volume_basis":snapshot.basis.volume_basis, "symbol":snapshot.symbol,
                    "candle_source_id":snapshot.source_id,
                    "candle_received_at_utc":snapshot.received_at_utc.isoformat()}
        if identity is None or any(identity.get(k)!=v for k,v in expected.items()):
            raise ValueError("Massive chart candle identity differs from stored indicators")
        if set(self._targets) != set(INITIAL_TARGETS+VOLUME_TARGETS):
            raise ValueError("Massive chart requires every stored indicator target")
        return identity

    @property
    def targets(self):
        return tuple(t for t in TARGET_ORDER if t in self._targets)

    @property
    def has_massive_inputs(self):
        return any(a.config["source_identity"].get("massive_inputs") is not None
                   for a in self._attachments.values())

    @property
    def rolling_seconds(self):
        quote = self._attachments.get("quote")
        return quote.config["rolling_seconds"] if quote is not None else None

    @property
    def descriptions(self):
        return tuple(
            f"{kind} · {a.reader.path.name} · {a.generation[:12]} · {a.config['reference_policy']}"
            + (" · Schwab quotes / Massive OHLCV and reference"
               if a.config["source_identity"].get("massive_inputs") else "")
            for kind,a in sorted(self._attachments.items())
        )

    def window(self, *, symbol, session_date, target, end, start=None, rolling_seconds=60):
        """Inclusive stored publications; predecessor is strictly before start."""
        def missing(reason,attachment=None):
            return StoredSeriesWindow(target,attachment.kind if attachment else None,
                attachment.config["reference_policy"] if attachment else None,(),None,reason)
        if session_date != self.day:
            return missing("No attached stored generation for this trading date.")
        end_us = _us(end)
        start_us = _us(start) if start is not None else None
        if (end.astimezone(ET).date() != self.day
                or (start is not None and (start.astimezone(ET).date() != self.day or start_us>end_us))):
            raise ValueError("Stored series window must be ordered within the displayed session date")
        attachment = self._targets.get(target)
        if attachment is None:
            return missing("No attached generation for this indicator.")
        if (target in (RAW_TARGET,NORMALIZED_TARGET)
                and rolling_seconds != attachment.config["rolling_seconds"]):
            return missing(f"Stored rolling window is {attachment.config['rolling_seconds']} s; "
                           f"selected window is {rolling_seconds} s.",attachment)
        symbol = symbol.strip().upper()
        key = (attachment.kind,symbol,target)
        with self._lock:
            if _file_identity(attachment.reader.path) != attachment.identity:
                raise ValueError("Attached indicator database changed; restart with verified evidence")
            if key not in self._cache:
                points = tuple(attachment.reader.iter_series(symbol,target))
                if _file_identity(attachment.reader.path) != attachment.identity:
                    raise ValueError("Attached indicator database changed during read")
                self._cache[key] = (tuple(_us(p.evaluated_at_utc) for p in points),points)
                if len(self._cache) > self._cache_limit:
                    self._cache.popitem(last=False)
            else:
                self._cache.move_to_end(key)
            times,points = self._cache[key]
        if not points:
            return missing("No stored series for this symbol and indicator.",attachment)
        lo = bisect_left(times,start_us) if start_us is not None else 0
        hi = bisect_right(times,end_us)
        previous = points[lo-1] if lo else None
        visible = points[lo:hi]
        return StoredSeriesWindow(target,attachment.kind,attachment.config["reference_policy"],
            visible,previous,"" if visible or previous else "No stored publication at or before the replay time.")

    def as_of(self, *, symbol, session_date, target, at, rolling_seconds=60):
        return self.window(symbol=symbol,session_date=session_date,target=target,
                           start=at,end=at,rolling_seconds=rolling_seconds)


def stored_indicator_summary(html,catalog,overlay,*,rolling_seconds):
    """Small opt-in diagnostic on the Indicators tab; plotting follows later."""
    header = html.Summary("Stored indicator series · read-only")
    if overlay is None:
        return html.Details([header,html.P("No selected chart symbol.")],
                            id="stored-indicator-summary",open=True)
    if overlay.session_date != catalog.day:
        return html.Details([header,html.P("No attached stored generation for this trading date.",
                            id="stored-indicator-context")],id="stored-indicator-summary",open=True)
    rows = []
    for target in catalog.targets:
        result = catalog.as_of(symbol=overlay.symbol,session_date=overlay.session_date,
                               target=target,at=overlay.replay_time_utc,rolling_seconds=rolling_seconds)
        point = result.latest
        r = point.result if point is not None else None
        def stamp(value):
            return value.astimezone(ET).strftime("%H:%M:%S.%f").rstrip("0").rstrip(".")+" ET" if value else "—"
        value = "—" if r is None or r.value is None else (
            f"{r.value:,}" if r.unit == "shares" else f"{r.value:.8g} {r.unit}")
        rows.append(html.Tr([
            html.Td(INDICATOR_DEFINITIONS[target].name),
            html.Td(value,id=f"stored-indicator-{target}-value"),
            html.Td(r.status if r is not None else "Not stored",
                    title=r.reason if r is not None else result.reason),
            html.Td(stamp(point.evaluated_at_utc) if point else "—"),
            html.Td(stamp(r.through_utc) if r is not None else "—"),
            html.Td(result.reason or result.source_kind or ""),
        ]))
    return html.Details([
        header,
        html.P(f"{overlay.session_date} · {overlay.symbol} · through replay cursor "
               +overlay.replay_time_utc.astimezone(ET).strftime("%H:%M:%S ET"),
               id="stored-indicator-context"),
        html.P("Retrospective completed generations, not original live availability. "
               "Stored values remain separate from the calculated snapshot above."),
        html.Ul([html.Li(line) for line in catalog.descriptions]),
        html.Table([html.Thead(html.Tr([html.Th(s) for s in
                    ("Indicator","Stored value","Quality","Published","Data through","Source / note")])),
                    html.Tbody(rows)],className="indicator-summary-table"),
    ],id="stored-indicator-summary",open=False,className="indicator-source-details")
