"""Read-only evidence for possible quote-counter daily normalization.

Endpoint proximity is not proof of exact opening/closing counter semantics.
This diagnostic does not construct or persist a historical denominator.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from .indicator_core import valid_volume_count
from .quote_volume_indicators import QuoteCounterSample, _provider_time, _reference_kind


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def read_counter_rows(journal, day, symbols):
    sql = """
        SELECT a.acquisition_id, a.channel, a.scheduled_at_utc,
               a.completed_at_utc, o.request_started_at_utc, o.response_received_at_utc,
               o.status, o.realtime,
               o.quote_total_volume, o.quote_time_ms, o.quote_trade_time_ms,
               o.regular_market_trade_time_ms
        FROM quote_observation AS o JOIN quote_acquisition AS a
          ON a.acquisition_id=o.acquisition_id
        WHERE o.symbol=? AND a.session_date=?
    """
    with closing(sqlite3.connect(Path(journal).resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=2.0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return {symbol: [dict(row) for row in db.execute(sql, (symbol, str(day)))]
                for symbol in symbols}


def ordered_counter_samples(rows, opening, closing):
    """Use the same receipt-ordered validity gate in both historical diagnostics."""
    samples = []
    for row in rows:
        if row["status"] != "quote" or row["realtime"] != 1:
            continue
        value = valid_volume_count(row["quote_total_volume"])
        received = _timestamp(row["response_received_at_utc"])
        scheduled = _timestamp(row["scheduled_at_utc"])
        available = _timestamp(row["completed_at_utc"])
        if (value is None or received is None or scheduled is None or available is None
                or not opening <= received < closing or not opening <= scheduled < closing
                or available < received):
            continue
        samples.append(QuoteCounterSample(
            value, received, available, row["acquisition_id"], row["channel"],
            _provider_time(row["quote_time_ms"]),
            _provider_time(row["quote_trade_time_ms"]),
            _provider_time(row["regular_market_trade_time_ms"]),
        ))
    samples.sort(key=lambda s: (s.received_at_utc, s.available_at_utc, s.acquisition_id))
    return samples


def summarize_counter_rows(rows, opening, closing):
    """Measure recorded endpoints of valid regular-session samples only."""
    samples = ordered_counter_samples(rows, opening, closing)
    if not samples:
        return {"samples": 0, "opening_lag_seconds": None, "closing_lag_seconds": None,
                "provisional_opening": False, "decreases": 0, "conflicts": 0,
                "clean_5s_endpoints": False, "clean_35s_endpoints": False}
    first, last = samples[0], samples[-1]
    open_lag = (first.received_at_utc-opening).total_seconds()
    close_lag = (closing-last.received_at_utc).total_seconds()
    decreases = sum(b.value < a.value for a, b in zip(samples, samples[1:]))
    conflicts = sum(a.received_at_utc == b.received_at_utc and a.value != b.value
                    for a, b in zip(samples, samples[1:]))
    clean = len(samples) >= 2 and not decreases and not conflicts
    return {
        "samples": len(samples), "opening_lag_seconds": open_lag,
        "closing_lag_seconds": close_lag,
        "provisional_opening": _reference_kind(first, opening) == "provisional_opening",
        "decreases": decreases, "conflicts": conflicts,
        "clean_5s_endpoints": clean and max(open_lag, close_lag) <= 5,
        "clean_35s_endpoints": clean and max(open_lag, close_lag) <= 35,
    }
