"""Read-only receipt-order counter-decrease evidence, not a counter repair policy."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path

from .quote_daily_coverage import _timestamp, ordered_counter_samples

CHANNELS = {"uni", "focus", "hot"}
NEARBY = timedelta(seconds=120)


@dataclass(frozen=True)
class AlertChange:
    at: datetime
    urgent: dict
    changed: dict


@dataclass(frozen=True)
class AlertHistory:
    status: str
    changes: tuple[AlertChange, ...] = ()
    times: tuple[datetime, ...] = ()
    error: str | None = None


def read_alert_history(path):
    """Read supervisor urgent-state changes, not popup/acknowledgement events.

    Refuse a damaged log rather than interpreting missing evidence as no alert.
    """
    previous = {}
    changes = []
    try:
        with Path(path).open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                obj = json.loads(line)
                at = _timestamp(obj["at"])
                current = obj["urgent"]
                if (at is None or not isinstance(current, dict)
                        or any(not isinstance(k, str) or not isinstance(v, str)
                               for k, v in current.items())
                        or (changes and at < changes[-1].at)):
                    raise ValueError(f"Invalid or out-of-order alert record at line {number}")
                changed = {k: (previous.get(k), current.get(k))
                           for k in sorted(previous.keys() | current.keys())
                           if previous.get(k) != current.get(k)}
                changes.append(AlertChange(at, current, changed))
                previous = current
    except FileNotFoundError:
        return AlertHistory("missing")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as error:
        return AlertHistory("unreadable", error=str(error))
    if not changes:
        return AlertHistory("empty")
    return AlertHistory("present", tuple(changes), tuple(c.at for c in changes))


def _relevant(key, channels):
    prefix = key.split(":", 1)[0].lower()
    return prefix in channels or prefix not in CHANNELS


def alert_context(history, receipt, channels):
    """Last recorded state and changes within +/-120 s of lower receipt."""
    if history.status != "present":
        return None, None, ()
    index = bisect_right(history.times, receipt) - 1
    active = (None if index < 0 else
              {k: v for k, v in history.changes[index].urgent.items()
               if _relevant(k, channels)})
    start = bisect_left(history.times, receipt - NEARBY)
    stop = bisect_right(history.times, receipt + NEARBY)
    nearby = []
    for change in history.changes[start:stop]:
        changed = {k: v for k, v in change.changed.items() if _relevant(k, channels)}
        if changed:
            nearby.append((change.at, changed))
    # A log beginning after this window cannot certify that no change occurred.
    near = bool(nearby) if nearby or history.times[0] <= receipt - NEARBY else None
    return active, near, tuple(nearby)


def _seconds(a, b):
    return round((a - b).total_seconds(), 6) if a is not None and b is not None else None


def _older(a, b):
    return b < a if a is not None and b is not None else None


def _request_start(sample, row):
    start = _timestamp(row.get("request_started_at_utc"))
    return start if start is not None and start <= sample.received_at_utc else None


def _stamp(value):
    return value.isoformat() if value is not None else None


def describe(sample, row):
    if sample is None:
        return None
    start = _request_start(sample, row)
    scheduled = _timestamp(row.get("scheduled_at_utc"))
    return {
        "channel": sample.channel, "id": sample.acquisition_id, "Q": sample.value,
        "scheduled": _stamp(scheduled), "start": _stamp(start),
        "received": _stamp(sample.received_at_utc),
        "completed": _stamp(sample.available_at_utc),
        "request_seconds": _seconds(sample.received_at_utc, start),
        "start_lag_seconds": _seconds(start, scheduled),
        "quote_time": _stamp(sample.quote_time_utc),
        "trade_time": _stamp(sample.trade_time_utc),
        "regular_trade_time": _stamp(sample.regular_trade_time_utc),
    }


def pair_context(a, b, row_a, row_b, history):
    start_a, start_b = _request_start(a, row_a), _request_start(b, row_b)
    different = a.channel != b.channel
    overlap = (None if start_a is None or start_b is None else
               max(start_a, start_b) < min(a.received_at_utc, b.received_at_utc))
    active, near, nearby = alert_context(history, b.received_at_utc, {a.channel, b.channel})
    flags = {
        "different_channel": different,
        "request_overlap": overlap,
        "cross_channel_overlap": different and overlap,
        "later_receipt_started_earlier": _older(start_a, start_b),
        "later_receipt_older_quote_time": _older(a.quote_time_utc, b.quote_time_utc),
        "later_receipt_older_trade_time": _older(a.trade_time_utc, b.trade_time_utc),
        "later_receipt_older_regular_trade_time": _older(a.regular_trade_time_utc, b.regular_trade_time_utc),
        "later_receipt_earlier_acquisition_completion": b.available_at_utc < a.available_at_utc,
        "relevant_alert_last_logged_active": None if active is None else bool(active),
        "relevant_alert_transition_nearby": near,
    }
    return flags, active, nearby


def count_flags(stats, flags):
    stats["pairs"] += 1
    for name, value in flags.items():
        if value is not None:
            stats[name + "_known"] += 1
            stats[name + "_yes"] += int(value)


def analyze_pairs(rows, opening, closing, history):
    """Compare decreases to all other adjacent valid pairs from the same evidence."""
    samples = ordered_counter_samples(rows, opening, closing)
    by_id = {row["acquisition_id"]: row for row in rows}
    decreasing, other, channel_pairs = Counter(), Counter(), Counter()
    drops = []
    for i in range(1, len(samples)):
        a, b = samples[i-1:i+1]
        row_a, row_b = by_id[a.acquisition_id], by_id[b.acquisition_id]
        flags, active, nearby = pair_context(a, b, row_a, row_b, history)
        if b.value >= a.value:
            count_flags(other, flags)
            continue
        count_flags(decreasing, flags)
        channel_pairs[a.channel + "->" + b.channel] += 1
        following = samples[i+1] if i+1 < len(samples) else None
        recovery = None if following is None else following.value >= a.value
        if recovery is not None:
            decreasing["next_recovers_known"] += 1
            decreasing["next_recovers_yes"] += int(recovery)
        nearest = sorted(nearby, key=lambda c: (abs(c[0]-b.received_at_utc), c[0]))
        drops.append({
            "drop_shares": a.value - b.value,
            "drop_percent_of_previous_counter": round(100*(a.value-b.value)/a.value, 8),
            "receipt_gap_seconds": _seconds(b.received_at_utc, a.received_at_utc),
            "previous": describe(a, row_a), "lower": describe(b, row_b),
            "next": describe(following, by_id[following.acquisition_id]) if following else None,
            "next_recovers_to_previous": recovery,
            "flags": flags, "last_logged_relevant_urgent": active,
            "nearby_relevant_alert_changes": len(nearby),
            "nearest_alert_changes": [
                {"at": _stamp(at), "seconds_from_lower_receipt": _seconds(at, b.received_at_utc),
                 "changed": changed}
                for at, changed in nearest[:3]
            ],
        })
    return {"valid_observations": len(samples), "decreasing": decreasing,
            "other": other, "decreasing_channel_pairs": channel_pairs, "drops": drops}
