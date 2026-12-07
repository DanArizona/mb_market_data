"""Nonsecret, explicitly enabled selection handoff for historical OHLCV.

The viewer may publish local intent but never owns a client, credentials,
or provider budget. Only a separately attended service can acquire data.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from threading import RLock

from .acquisition_health import atomic_json
from .observation_overlay import HISTORICAL_MINUTE_SOURCE
from .overlay_historical_evidence import _symbol

UTC = timezone.utc
CONTRACT = "historical-overlay-selection-v1"
SELECTION_TTL = 12
ACTIVE_TTL = {"READY":15, "WAITING_PACE":15, "AUTHENTICATING":300, "ACQUIRING":120}
TERMINAL = {"STOPPED","BUDGET_EXHAUSTED","FAILED"}


def now_utc():
    return datetime.now(UTC)


def timestamp(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("Historical service timestamp must be aware")
    return at.astimezone(UTC)


class HistoricalServiceChannel:
    """Scope the channel to one completed journal root, date, evidence root."""
    def __init__(self, evidence_root, market_data_root, day, *, clock=now_utc):
        self.evidence = Path(evidence_root).resolve()
        self.data = Path(market_data_root).resolve()
        self.day = day
        self.clock = clock
        self.root = (self.evidence/"_historical_service"/str(day)).resolve()
        if (not self.evidence.is_dir() or self.evidence.is_relative_to(self.data)
                or self.data.is_relative_to(self.evidence)
                or not self.root.is_relative_to(self.evidence)):
            raise ValueError("Unsafe historical service channel location")
        self.identity = {"contract":CONTRACT,"session_date":str(day),
                         "evidence_root":str(self.evidence),"market_data_root":str(self.data)}

    def _read(self, name):
        try:
            obj = json.loads((self.root/name).read_text(encoding="utf-8"))
            if not isinstance(obj,dict) or any(obj.get(k)!=v for k,v in self.identity.items()):
                return None
            if not re.fullmatch(r"[0-9a-f]{32}",str(obj.get("run_id",""))):
                return None
            return obj
        except (OSError,ValueError,TypeError):
            return None

    def status(self):
        """Return saved status only if identity and active heartbeat are valid."""
        obj = self._read("status.json")
        if obj is None:
            return None
        try:
            age = (self.clock()-timestamp(obj["at_utc"])).total_seconds()
            state = obj["state"]
            if age < -2:
                return None
            if state in ACTIVE_TTL and age<=ACTIVE_TTL[state]:
                return obj
            if state in TERMINAL:
                return obj
        except (KeyError,TypeError,ValueError):
            pass
        return None

    def write_status(self, run_id, state, **values):
        atomic_json(self.root/"status.json",dict(self.identity,run_id=run_id,state=state,
                    at_utc=self.clock().astimezone(UTC).isoformat(),**values))

    def publish_selection(self, symbol, run_id):
        status = self.status()
        if status is None or status["run_id"]!=run_id or status["state"] not in ACTIVE_TTL:
            return False
        atomic_json(self.root/"selected.json",dict(self.identity,run_id=run_id,
                    symbol=_symbol(symbol),selected_at_utc=self.clock().astimezone(UTC).isoformat()))
        return True

    def selected(self, run_id):
        obj = self._read("selected.json")
        if obj is None or obj["run_id"]!=run_id:
            return None
        try:
            age = (self.clock()-timestamp(obj["selected_at_utc"])).total_seconds()
            if not -2<=age<=SELECTION_TTL:
                return None
            return _symbol(obj["symbol"])
        except (KeyError,TypeError,ValueError):
            return None


class HistoricalSelectionBridge:
    """One viewer tick publishes intent, then notices new immutable evidence."""
    def __init__(self, channel):
        self.channel = channel
        self._seen = {}
        self._lock = RLock()

    def tick(self, controller):
        with self._lock:
            current = controller.snapshot().observation_overlay
            if current is None or current.session_date!=self.channel.day:
                return False,"Historical acquisition: no matching selected chart."
            symbol = _symbol(current.symbol)
            status = self.channel.status()
            if status is not None and status["state"] in ACTIVE_TTL:
                # Heartbeat latest selection only. A stopped viewer's intent
                # expires; a restarted worker requires its own new run ID.
                self.channel.publish_selection(symbol,status["run_id"])
            changed = False
            folder = (self.channel.evidence/f"{self.channel.day}-{symbol}"/"minute").resolve()
            if not folder.is_relative_to(self.channel.evidence):
                raise ValueError("Unsafe historical evidence path")
            manifest = folder/"manifest.json"
            if manifest.is_file():
                st = manifest.stat()
                stamp = (st.st_size,st.st_mtime_ns,st.st_ctime_ns)
                if self._seen.get(symbol)!=stamp:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    digest = data["sha256"]["price_history_raw.json"]
                    already_loaded = (current.cache is not None
                        and current.cache.source==HISTORICAL_MINUTE_SOURCE
                        and current.cache.source_payload_sha256==digest)
                    if already_loaded:
                        self._seen[symbol]=stamp
                    else:
                        # Controller verifies current symbol under its lock.
                        # Never switch the chart to an earlier request result.
                        changed = controller.refresh_historical_overlay(symbol)
                        if changed:self._seen[symbol]=stamp
            if status is None:
                return changed,f"{symbol}: historical acquisition service unavailable; saved evidence only."
            counts = f"{status.get('requests_used',0)}/{status.get('max_requests','?')} requests"
            receipt = status.get("results",{}).get(symbol,{})
            state = receipt.get("status")
            if status.get("processing_symbol")==symbol and status["state"] in ACTIVE_TTL:
                state = status["state"]
            if state is None:
                state = status["state"] if status["state"] in TERMINAL else "selection pending"
            return changed,f"{symbol}: {state} · historical service {status['state']} · {counts}."
