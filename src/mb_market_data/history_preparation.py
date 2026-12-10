"""Bounded preparation of reusable provider-history volume references.

The default path uses local evidence only. An optional injected client factory
is invoked once, and only when an explicitly enabled acquisition is needed.
There are no credentials, provider clients, or live polling hooks in this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from importlib.metadata import version
import math
from pathlib import Path
import re
import time as time_module
from typing import Any, Callable, Mapping, Sequence

from .history_stats import HistoryRequest, HistoryStore, SessionSpec
from .acquisition_health import operation_lock
from .observation_overlay import ET, OverlayCandle
from .observation_overlay_acquisition import (
    _epoch_ms_to_et, _number, _read_response_payload, _response_status, _volume,
)

UTC = timezone.utc
SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.-]{0,19}$")


@dataclass(frozen=True, slots=True)
class HistoryCalendar:
    target: SessionSpec
    prior_sessions: tuple[SessionSpec, ...]
    calendar_version: str


def load_history_calendar(target_session: date, lookback_sessions: int = 30) -> HistoryCalendar:
    """Resolve actual prior trading sessions; no weekday or 16:00 fallback."""
    if isinstance(lookback_sessions, bool) or not isinstance(lookback_sessions, int) or lookback_sessions < 1:
        raise ValueError("lookback_sessions must be a positive integer")
    if not isinstance(target_session, date) or isinstance(target_session, datetime):
        raise ValueError("target_session must be a date")
    try:
        import exchange_calendars as xcals
    except ImportError as error:
        raise ValueError(
            "History preparation needs exchange_calendars. Use the closeout-qa "
            "environment; the read-only dashboard does not need this package."
        ) from error
    # The wider calendar interval accommodates weekends and holidays without
    # assuming that any specific date is a trading session.
    first = target_session - timedelta(days=max(120, lookback_sessions * 3))
    calendar = xcals.get_calendar(
        "XNYS", start=str(first), end=str(target_session + timedelta(days=7)),
    )
    if not calendar.is_session(str(target_session)):
        raise ValueError(f"{target_session} is not a scheduled XNYS trading session")
    # The requested construction start may be a weekend/holiday preceding
    # calendar.first_session. Enumerate the already bounded session index so
    # that date-range validation cannot reject that non-session start.
    dates = tuple(label.date() for label in calendar.sessions if label.date() < target_session)
    if len(dates) < lookback_sessions:
        raise ValueError("Calendar does not provide the required prior trading sessions")

    def specification(day: date) -> SessionSpec:
        return SessionSpec(
            day,
            calendar.session_open(str(day)).to_pydatetime().astimezone(ET),
            calendar.session_close(str(day)).to_pydatetime().astimezone(ET),
        )

    return HistoryCalendar(
        specification(target_session),
        tuple(specification(day) for day in dates[-lookback_sessions:]),
        "XNYS/exchange_calendars/" + version("exchange-calendars"),
    )


def normalize_history_symbols(symbols: Sequence[str]) -> tuple[str, ...]:
    selected: list[str] = []
    for value in symbols:
        symbol = value.strip().upper() if isinstance(value, str) else ""
        if not SYMBOL_PATTERN.fullmatch(symbol) or ".." in symbol:
            raise ValueError("History symbols must be exact equity ticker symbols")
        if symbol not in selected:
            selected.append(symbol)
    if not selected:
        raise ValueError("At least one history symbol is required")
    return tuple(selected)


def parse_historical_payload(
    payload: Mapping[str, Any], *, symbol: str, sessions: Sequence[SessionSpec],
) -> tuple[OverlayCandle, ...]:
    """Validate returned order and normalize only requested regular sessions.

    Missing bars remain missing. Extra days or extended-hours bars returned by
    the provider are preserved in raw evidence but cannot enter this feature.
    """
    symbol = normalize_history_symbols((symbol,))[0]
    if not isinstance(payload, Mapping) or payload.get("symbol") != symbol:
        raise ValueError("Historical response symbol does not match the request")
    raw = payload.get("candles")
    if not isinstance(raw, list):
        raise ValueError("Historical response must contain a candle list")
    by_day = {session.day: session for session in sessions}
    if len(by_day) != len(sessions):
        raise ValueError("Requested historical sessions contain duplicate dates")
    bars: list[OverlayCandle] = []
    previous: datetime | None = None
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("Historical candle must be a JSON object")
        start = _epoch_ms_to_et(item.get("datetime"))
        if previous is not None and start <= previous:
            raise ValueError("Historical candles contain duplicate or out-of-order timestamps")
        previous = start
        session = by_day.get(start.date())
        if session is None or not session.opens_at <= start < session.closes_at:
            continue
        bar = OverlayCandle(
            symbol, start, _number(item, "open"), _number(item, "high"),
            _number(item, "low"), _number(item, "close"), _volume(item),
        )
        if bar.end_et > session.closes_at:
            raise ValueError("Historical candle extends beyond its scheduled regular session")
        bars.append(bar)
    return tuple(bars)


def _aware_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("History preparation clock must be timezone-aware")
    return value.astimezone(UTC)


def prepare_volume_history(
    market_data_root: str | Path,
    symbols: Sequence[str], *,
    target_session: date,
    fetch_missing: bool = False,
    refresh_history: bool = False,
    max_requests: int = 5,
    request_spacing_seconds: float = 1.0,
    max_symbols: int | None = None,
    calendar_loader: Callable[[date], HistoryCalendar] = load_history_calendar,
    client_factory: Callable[[], Any] | None = None,
    now_factory: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time_module.sleep,
    stop_requested: Callable[[], bool] = lambda: False,
    progress: Callable[[dict[str, Any]], None] | None = None,
    close_client: bool = True,
) -> dict[str, Any]:
    """Prepare each requested symbol from saved evidence, optionally filling gaps.

    Request accounting counts application calls to price_history, including
    failed calls. The injected SDK may make its own retries/token calls; those
    transport counts remain explicitly unmeasured. No application retry is added.
    The default client is owned here; a controller may explicitly borrow its
    existing client with close_client=False. Cancellation is checked between
    symbols and immediately before each new request; completed work is retained.
    """
    if refresh_history and not fetch_missing:
        raise ValueError("--refresh-history requires --fetch-missing")
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 0:
        raise ValueError("max_requests must be a nonnegative integer")
    if (isinstance(request_spacing_seconds, bool)
            or not isinstance(request_spacing_seconds, (int, float))
            or not math.isfinite(request_spacing_seconds) or request_spacing_seconds < 0):
        raise ValueError("request_spacing_seconds must be finite and nonnegative")
    if max_symbols is not None and (
        isinstance(max_symbols, bool) or not isinstance(max_symbols, int) or max_symbols < 1
    ):
        raise ValueError("max_symbols must be a positive integer")
    selected = normalize_history_symbols(symbols)
    roster = selected[:max_symbols] if max_symbols is not None else selected
    root = Path(market_data_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("The configured market-data root must already exist")
    calendar = calendar_loader(target_session)
    if calendar.target.day != target_session:
        raise ValueError("Calendar target does not match the requested session")
    if not calendar.prior_sessions:
        raise ValueError("Calendar must provide prior trading sessions")
    started = _aware_utc(now_factory())
    if any(session.closes_at > started for session in calendar.prior_sessions):
        raise ValueError("A requested historical session has not yet completed")
    # The manual CLI and automatic controller share this per-root OS lock.
    # Refuse overlapping preparation before contacting the provider.
    with operation_lock("history-preparation:" + str(root).casefold()):
        store = HistoryStore(root)
        attempts = 0
        client = None
        auth_error: str | None = None
        rows: list[dict[str, Any]] = []
        cleanup_warning: str | None = None
        stopped = False
        try:
            for symbol in roster:
                if stop_requested():
                    stopped = True
                    break
                row: dict[str, Any] = {"symbol": symbol, "acquisition": "not_needed"}
                rows.append(row)
                try:
                    request = HistoryRequest(
                        symbol, calendar.target, calendar.prior_sessions,
                        calendar_version=calendar.calendar_version,
                        lookback_sessions=len(calendar.prior_sessions),
                    )
                    missing = store.missing_sessions(request)
                    needed = calendar.prior_sessions if refresh_history else store.unacquired_sessions(request)
                    if missing and not needed:
                        row["acquisition"] = "known_coverage_gaps"
                    if needed and not fetch_missing:
                        row["acquisition"] = "local_only"
                    elif needed and attempts >= max_requests:
                        row["acquisition"] = "request_limit"
                    elif needed:
                        if client is None and auth_error is None:
                            try:
                                if client_factory is None:
                                    raise ValueError("No authenticated client factory was supplied")
                                client = client_factory()
                                if client is None:
                                    raise ValueError("Client factory returned no client")
                            except Exception as error:
                                # Never echo exception payloads from credential code.
                                auth_error = f"Credential initialization failed ({type(error).__name__})"
                        if auth_error is not None:
                            row.update(acquisition="authentication_error", acquisition_detail=auth_error)
                        else:
                            if attempts and request_spacing_seconds:
                                sleep(request_spacing_seconds)
                            if stop_requested():
                                row.update(acquisition="cancelled", status="deferred",
                                           reason="Preparation stopped before the next provider request.")
                                stopped = True
                                break
                            begin = _aware_utc(now_factory())
                            attempts += 1
                            parameters = {
                                "periodType": "day", "frequencyType": "minute", "frequency": 5,
                                "startDate": needed[0].opens_at, "endDate": needed[-1].closes_at,
                                "needExtendedHoursData": False, "needPreviousClose": False,
                            }
                            try:
                                response = client.price_history(symbol, **parameters)
                            except Exception as error:
                                row.update(
                                    acquisition="request_error",
                                    acquisition_detail=f"Price-history call failed ({type(error).__name__})",
                                )
                            else:
                                received = _aware_utc(now_factory())
                                if received < begin:
                                    raise ValueError("History response clock regressed")
                                if not bool(getattr(response, "ok", False)):
                                    row.update(
                                        acquisition="request_error",
                                        acquisition_detail=f"Price-history HTTP {_response_status(response)}",
                                    )
                                else:
                                    row["acquisition"] = "validation_error"
                                    payload, raw = _read_response_payload(response)
                                    bars = parse_historical_payload(payload, symbol=symbol, sessions=needed)
                                    metadata = {
                                        "source_method": "schwabdev.Client.price_history",
                                        "symbol": symbol,
                                        "parameters": {
                                            key: value.isoformat() if isinstance(value, datetime) else value
                                            for key, value in parameters.items()
                                        },
                                        "request_started_at_utc": begin.isoformat(),
                                        "response_received_at_utc": received.isoformat(),
                                        "http_status": _response_status(response),
                                        "application_attempt": attempts,
                                        "sdk_transport_attempts": "not_measured",
                                        "adjustment_policy": "provider_supplied_not_independently_established",
                                    }
                                    source_id = store.ingest(
                                        symbol=symbol, bars=bars, sessions=tuple(needed), raw_payload=raw,
                                        acquired_at_utc=received, request_metadata=metadata,
                                    )
                                    row.update(acquisition="saved", source_id=source_id, bars_received=len(bars))
                    baseline = store.prepare(request, prepared_at_utc=_aware_utc(now_factory()))
                    coverage = store.session_coverage(request)
                    row.update(
                        status=baseline.status, reason=baseline.reason,
                        definition_version=baseline.definition_version,
                        available_boundaries=sum(point.median_volume is not None for point in baseline.points),
                        expected_boundaries=len(baseline.points),
                        missing_history_sessions=[str(day) for day in baseline.points[-1].missing_sessions],
                        sparse_history_sessions=[str(s.day) for s, n, expected in coverage if n is not None and 0 < n < expected],
                        empty_history_sessions=[str(s.day) for s, n, _ in coverage if n == 0],
                        no_source_history_sessions=[str(s.day) for s, n, _ in coverage if n is None],
                        returned_regular_bars=sum(n or 0 for _, n, _ in coverage),
                    )
                except Exception as error:
                    row.update(status="error", reason=f"{type(error).__name__}: {error}")
                if progress is not None:
                    progress({"requested_symbols": len(selected), "processed_symbols": len(rows),
                              "ready_symbols": sum(r.get("status") == "ready" for r in rows),
                              "application_price_history_attempts": attempts,
                              "last_symbol": symbol})
        finally:
            if client is not None and close_client:
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception as error:
                        cleanup_warning = f"Provider client cleanup failed ({type(error).__name__})"
        ready = sum(row.get("status") == "ready" for row in rows)
        acquisition_failures = {"request_limit", "authentication_error", "request_error", "validation_error"}
        complete = not stopped and ready == len(selected) and not any(
            row.get("acquisition") in acquisition_failures for row in rows
        )
        result = {
            "result": "READY" if complete else "INCOMPLETE",
            "target_session": str(target_session),
            "lookback_sessions": len(calendar.prior_sessions),
            "history_first_session": str(calendar.prior_sessions[0].day),
            "history_last_session": str(calendar.prior_sessions[-1].day),
            "calendar_version": calendar.calendar_version,
            "database": str(store.database_path),
            "provider_data": str(store.provider_data_root),
            "requested_symbols": len(selected), "selected_symbols": len(roster),
            "deferred_symbols": len(selected) - len(rows) + sum(r.get("status") == "deferred" for r in rows),
            "processed_symbols": sum(r.get("status") != "deferred" for r in rows),
            "stopped": stopped, "ready_symbols": ready,
            "provider_fetch_enabled": fetch_missing,
            "application_price_history_attempts": attempts,
            "sdk_transport_attempts": "not_measured",
            "rows": rows,
        }
        if cleanup_warning:
            result["cleanup_warning"] = cleanup_warning
        return result
