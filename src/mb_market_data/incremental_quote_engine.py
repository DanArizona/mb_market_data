"""Offline-first incremental state for the quote-based indicators.

Consume complete schema-v2 replay events in their causal order. Retain one
symbol's bounded receipt window and coherent price evidence, rather than an
all-day copy of the quote journal. This module performs no I/O, acquisition,
thread scheduling, persistence, or live-controller integration.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import MappingProxyType
from typing import Mapping

from .indicator_core import (
    IndicatorResult, ROLLING_QUOTE_COUNTER_VOLUME, ROLLING_QUOTE_DAILY_CANDLE_RATIO, SESSION_PRICE_RANGE,
    SESSION_POSITIVE_RANGE, SESSION_NEGATIVE_RANGE, valid_share_count,
)
from .observation_overlay import ET, MembershipBand, OverlayQuotePoint
from .history_stats import PreparedBaseline, BaselinePoint
from .indicator_history_reference import DailyCandleReference, baseline_matches, daily_candle_reference
from .price_range_indicators import (
    PriceRangeSnapshot, _assemble_range, price_range_evidence, price_range_from_evidence,
)
from .quote_journal_replay import MembershipRevisionEvent, QuoteAcquisitionEvent, _event_sort_key
from .quote_volume_indicators import (
    DEFAULT_ROLLING_SECONDS, ROLLING_SECONDS_OPTIONS, QuoteCounterSample, RollingQuoteWindow,
    counter_sample, eligible_quote_times, empty_rolling_window, _rolling_window,
)

UTC = timezone.utc
RAW_TARGET = ROLLING_QUOTE_COUNTER_VOLUME.definition_id
NORMALIZED_TARGET = ROLLING_QUOTE_DAILY_CANDLE_RATIO.definition_id
PRICE_TARGETS = (SESSION_PRICE_RANGE.definition_id, SESSION_POSITIVE_RANGE.definition_id,
                 SESSION_NEGATIVE_RANGE.definition_id)
INITIAL_TARGETS = (RAW_TARGET, NORMALIZED_TARGET, *PRICE_TARGETS)
EMPTY_REFERENCE = daily_candle_reference(accepted_baseline=None, requested_baseline=None)
MAX_WINDOW = timedelta(seconds=max(ROLLING_SECONDS_OPTIONS))


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware event/evaluation time is required")
    return value.astimezone(UTC)


def _sample_key(sample):
    return sample.received_at_utc, sample.available_at_utc, sample.acquisition_id


@dataclass(frozen=True, slots=True)
class SharesOutstandingReference:
    """Latest stated same-session quote reference, not an inferred share count.

    The numeric value and validity are dependency inputs; the observation
    timestamp and acquisition ID identify the most recent provider statement.
    Repeated equal statements refresh provenance without changing the value.
    """
    value: int | None = None
    observed_at_utc: datetime | None = None
    acquisition_id: str | None = None
    reason: str = "Shares outstanding are unavailable in visible quote observations."


EMPTY_SHARES_REFERENCE = SharesOutstandingReference()


@dataclass(frozen=True, slots=True)
class QuoteEngineSnapshot:
    session_date: date
    symbol: str
    evaluated_at_utc: datetime
    tier: MembershipBand
    results: Mapping[str, IndicatorResult]
    rolling: RollingQuoteWindow | None
    price_ranges: PriceRangeSnapshot | None
    observed_outcomes: int
    retained_counter_samples: int
    rolling_daily_point: BaselinePoint | None = None
    history_reference: DailyCandleReference | None = None
    shares_reference: SharesOutstandingReference = EMPTY_SHARES_REFERENCE


class _SymbolState:
    """Receipt-sorted rolling input plus constant-size price and share references."""

    def __init__(self):
        self.samples: list[QuoteCounterSample] = []
        self.latest_counter_outcome = None
        self.best_price = self.best_price_key = None
        self.newest_price_reason = self.newest_price_key = None
        self.observed_outcomes = 0
        self.history_reference = EMPTY_REFERENCE
        self.shares_reference = EMPTY_SHARES_REFERENCE

    def _insert(self, sample):
        # Acquisition completion order is not necessarily receipt order.
        # Most samples append; overlapping channel batches can insert earlier.
        key = _sample_key(sample)
        if not self.samples or key > _sample_key(self.samples[-1]):
            self.samples.append(sample)
        else:
            self.samples.insert(bisect_right(self.samples,key,key=_sample_key),sample)
        boundary = self.samples[-1].received_at_utc - MAX_WINDOW
        index = bisect_left(self.samples,boundary,key=lambda s:s.received_at_utc)
        if index:
            # Keep the whole equal-receipt group immediately before the
            # longest window. Shorter windows use the same retained samples.
            # An old predecessor also preserves the exact gap-quality result.
            previous = self.samples[index-1].received_at_utc
            keep = bisect_left(self.samples,previous,key=lambda s:s.received_at_utc)
            if keep:
                del self.samples[:keep]

    def _update_shares_reference(self, point):
        # Preserve the selected-symbol full-prefix reference contract: quote
        # status, same session (validated by apply), and availability order,
        # not trade/receipt time or the rolling-volume eligibility rules.
        if point.status != "quote":
            return
        raw = point.values.get("shares_outstanding")
        if raw is None:
            return  # absent statements do not invalidate a retained value
        previous = self.shares_reference
        key = (_utc(point.available_at_utc), point.acquisition_id)
        if previous.observed_at_utc is not None and key <= (
                previous.observed_at_utc, previous.acquisition_id):
            return
        value = valid_share_count(raw)
        self.shares_reference = SharesOutstandingReference(
            value, key[0], key[1],
            "" if value is not None else "Latest stated shares-outstanding value is invalid.",
        )

    def update(self, point, *, opening, closing, counter_enabled, price_enabled):
        self.observed_outcomes += 1
        self._update_shares_reference(point)
        times = eligible_quote_times(point, instant=point.available_at_utc,
                                    opening=opening, closing=closing)
        if times is None:
            return
        available, received = times
        if counter_enabled:
            sample = counter_sample(point,available=available,received=received)
            outcome = (available,point.acquisition_id,sample is not None)
            if self.latest_counter_outcome is None or outcome > self.latest_counter_outcome:
                self.latest_counter_outcome = outcome
            if sample is not None:
                self._insert(sample)
        if price_enabled:
            key, reason, ref = price_range_evidence(
                point,available=available,received=received,opening=opening,closing=closing,
            )
            if self.newest_price_key is None or key > self.newest_price_key:
                self.newest_price_key, self.newest_price_reason = key, reason
            if ref is not None and (self.best_price_key is None or key > self.best_price_key):
                self.best_price_key, self.best_price = key, ref

    def rolling_at(self, *, instant, opening, closing, seconds):
        if instant < opening:
            return empty_rolling_window(seconds,"waiting","The regular session has not opened.")
        if not self.samples:
            return empty_rolling_window(
                seconds,"waiting" if self.latest_counter_outcome is None else "unavailable",
                "No visible valid real-time quote volume with a regular-session receipt.",
            )
        return _rolling_window(
            self.samples,instant=instant,opening=opening,closing=closing,seconds=seconds,
            latest_outcome_valid=self.latest_counter_outcome[2],
        )

    def ranges_at(self, *, instant, opening, closing):
        if instant < opening:
            return _assemble_range("waiting","The regular session has not opened.")
        return price_range_from_evidence(
            instant=instant,closing=closing,best=self.best_price,best_key=self.best_price_key,
            newest=self.newest_price_reason,newest_key=self.newest_price_key,
        )


class IncrementalQuoteEngine:
    """One session, one common explicitly configured active target set.

    Apply updates only to affected symbols. Evaluation is explicit and must
    not go backwards across the applied-event watermark; rebuild from replay
    for backward seeks. A time-only evaluation rechecks freshness even if
    no new event arrives. No global dependency scheduler is introduced yet.

    Membership changes select the active roster, not which prior observations
    exist. Keep compact state for departed symbols so a late acquisition from
    an earlier membership revision or re-admission does not erase evidence.
    """

    def __init__(self, *, session_date, session_open, session_close,
                 active_targets=INITIAL_TARGETS, rolling_seconds=DEFAULT_ROLLING_SECONDS,
                 poll_seconds_by_run=None, live_mode=False):
        self.session_date = session_date
        self.opening,self.closing = _utc(session_open),_utc(session_close)
        if (self.opening>=self.closing or self.opening.astimezone(ET).date()!=session_date
                or self.closing.astimezone(ET).date()!=session_date
                or any(t.second or t.microsecond or t.minute%5 for t in (self.opening,self.closing))):
            raise ValueError("Matching aligned regular-session bounds are required")
        if type(rolling_seconds) is not int or rolling_seconds not in ROLLING_SECONDS_OPTIONS:
            raise ValueError("Unsupported rolling quote volume window")
        targets = tuple(active_targets)
        if not targets or len(set(targets))!=len(targets) or any(t not in INITIAL_TARGETS for t in targets):
            raise ValueError("Select distinct supported quote-indicator targets")
        self.active_targets = targets
        self.rolling_seconds = rolling_seconds
        self.live_mode = bool(live_mode)
        self._counter_enabled = RAW_TARGET in targets or NORMALIZED_TARGET in targets
        self._normalization_enabled = NORMALIZED_TARGET in targets
        self._price_enabled = any(t in PRICE_TARGETS for t in targets)
        self._poll_seconds = dict(poll_seconds_by_run or {})
        self._states: dict[str,_SymbolState] = {}
        self._tiers: dict[str,MembershipBand] = {}
        self._last_key = None
        self._history_watermark = None
        self._revision = -1

    def register_poll_cadence(self, mapping):
        """Add immutable run cadence metadata before consuming that run's events."""
        for run, seconds in mapping.items():
            seconds = tuple(seconds)
            if (not seconds or any(type(s) is not int or not 0<=s<60 for s in seconds)
                    or seconds != tuple(sorted(set(seconds)))):
                raise ValueError("Invalid run cadence")
            if run in self._poll_seconds and self._poll_seconds[run] != seconds:
                raise ValueError("Recorded run cadence changed")
            self._poll_seconds[run] = seconds

    @property
    def watermark(self):
        return max((t for t in (self._last_key[0] if self._last_key is not None else None,
                               self._history_watermark) if t is not None), default=None)

    @property
    def active_symbols(self):
        return tuple(sorted(self._tiers))

    @property
    def tracked_symbols(self):
        return tuple(sorted(self._states))

    def apply(self,event):
        """Return affected symbols; caller may evaluate only those targets."""
        if not isinstance(event,(MembershipRevisionEvent,QuoteAcquisitionEvent)):
            raise ValueError("Incremental engine requires complete schema-v2 replay events")
        key = _event_sort_key(event)
        instant = _utc(event.available_at_utc)
        if (instant.astimezone(ET).date()!=self.session_date
                or (self._last_key is not None and key<=self._last_key)
                or (self._history_watermark is not None and instant<self._history_watermark)):
            raise ValueError("Event session or causal order invalid; rebuild for replay")
        if isinstance(event,MembershipRevisionEvent):
            revision = event.revision
            if revision.session_date!=self.session_date or revision.revision!=self._revision+1:
                raise ValueError("Complete contiguous membership revisions starting at r0 are required")
            tiers = dict.fromkeys(revision.uni_symbols,MembershipBand.UNI)
            tiers.update(dict.fromkeys(revision.focus_symbols,MembershipBand.FOCUS))
            tiers.update(dict.fromkeys(revision.hot_symbols,MembershipBand.HOT))
            affected = tuple(sorted(s for s in self._tiers.keys()|tiers.keys()
                                    if self._tiers.get(s)!=tiers.get(s)))
            for symbol in tiers:
                if symbol not in self._states:
                    self._states[symbol] = _SymbolState()
            self._tiers,self._revision = tiers,revision.revision
        else:
            acquisition = event.acquisition
            if (self._revision<0 or acquisition.session_date!=self.session_date
                    or acquisition.channel not in ("uni","focus","hot")
                    or acquisition.channel_revision>self._revision):
                raise ValueError("Acquisition session or membership revision invalid")
            seen = set()
            # Validate identity for the entire batch before changing any symbol.
            for row in event.observations:
                if (row.symbol in seen or row.symbol not in self._states
                        or row.acquisition_id!=acquisition.acquisition_id
                        or row.channel!=acquisition.channel
                        or row.channel_revision!=acquisition.channel_revision
                        or row.scheduled_at_utc!=acquisition.scheduled_at_utc):
                    raise ValueError("Acquisition observation identity invalid")
                seen.add(row.symbol)
            for row in event.observations:
                point = OverlayQuotePoint(
                    instant,row.scheduled_at_utc,row.acquisition_id,row.channel,row.channel_revision,
                    row.status,row.detail,row.values,self._poll_seconds.get(acquisition.run_id),
                    row.response_received_at_utc,
                )
                self._states[row.symbol].update(
                    point,opening=self.opening,closing=self.closing,
                    counter_enabled=self._counter_enabled,price_enabled=self._price_enabled,
                )
            affected = tuple(row.symbol for row in event.observations)
        self._last_key = key
        return affected

    def update_history_reference(self, symbol, baseline: PreparedBaseline | None, *, at=None, error=None):
        """Install an explicitly read reference, not a lookup on each quote.

        A replacement or invalidation becomes effective at the supplied
        availability boundary. Rebuild if replaying before that boundary.
        Historical mode models prior-session references retrospectively;
        live mode additionally requires the recorded preparation timestamp.
        """
        if not self._normalization_enabled:
            raise ValueError("Normalized rolling target is not active")
        instant = _utc(at if at is not None else self.watermark)
        if (instant.astimezone(ET).date()!=self.session_date
                or (self.watermark is not None and instant<self.watermark)):
            raise ValueError("History update precedes applied evidence or belongs to another session")
        state = self._states[symbol]
        accepted = baseline if baseline is not None and baseline_matches(
            baseline,symbol=symbol,session_date=self.session_date,bounds=(self.opening,self.closing),
        ) else None
        reference = daily_candle_reference(accepted_baseline=accepted,requested_baseline=baseline,
                                            baseline_error=error)
        if reference.prepared_at_utc is not None:
            _utc(reference.prepared_at_utc)
        state.history_reference = reference
        self._history_watermark = instant
        return reference

    def evaluate(self,symbol,*,at=None):
        """Evaluate one symbol using already-applied evidence, never rescan a journal."""
        instant = _utc(at if at is not None else self.watermark)
        if (instant.astimezone(ET).date()!=self.session_date
                or (self.watermark is not None and instant<self.watermark)):
            raise ValueError("Evaluation precedes applied evidence or belongs to another session")
        state = self._states[symbol]
        rolling = (state.rolling_at(instant=instant,opening=self.opening,closing=self.closing,
                                   seconds=self.rolling_seconds) if self._counter_enabled else None)
        ranges = (state.ranges_at(instant=instant,opening=self.opening,closing=self.closing)
                  if self._price_enabled else None)
        results = {}
        daily_point = reference = None
        if rolling is not None:
            results[RAW_TARGET] = rolling.volume
            if self._normalization_enabled:
                reference = state.history_reference
                normalized,daily_point = reference.normalize(rolling,live_mode=self.live_mode,cutoff=instant)
                results[NORMALIZED_TARGET] = normalized
                if self.live_mode and reference.prepared_at_utc is not None and reference.prepared_at_utc>instant:
                    reference = None  # no future denominator/provenance in a visible snapshot
        if ranges is not None:
            results.update((r.definition_id,r) for r in (ranges.range,ranges.p_range,ranges.n_range))
        return QuoteEngineSnapshot(
            self.session_date,symbol,instant,self._tiers.get(symbol,MembershipBand.OUTSIDE_UNI),
            MappingProxyType({t:results[t] for t in self.active_targets}),rolling,ranges,
            state.observed_outcomes,len(state.samples),daily_point,reference,
            state.shares_reference,
        )
