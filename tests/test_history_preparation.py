"""Historical preparation reuses evidence and bounds optional provider work."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mb_market_data.history_preparation import (
    HistoryCalendar, load_history_calendar, parse_historical_payload,
    prepare_volume_history,
)
from mb_market_data.history_stats import SessionSpec
from mb_market_data.observation_overlay import ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "probes"))
import prepare_volume_history as command

DAY1 = date(2026, 11, 25)
DAY2 = date(2026, 11, 27)
TARGET = date(2026, 11, 30)
NOW = datetime(2026, 11, 29, 20, tzinfo=timezone.utc)


def at(day, hour=9, minute=30):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET)


def spec(day):
    # Explicit small synthetic sessions keep tests focused and deterministic.
    return SessionSpec(day, at(day), at(day, 9, 40))


CALENDAR = HistoryCalendar(spec(TARGET), (spec(DAY1), spec(DAY2)), "synthetic-calendar-v1")


def raw_bar(day, minute, volume=100):
    return {
        "datetime": int(at(day, 9, minute).timestamp() * 1000),
        "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
        "volume": volume,
    }


def payload(symbol="AAA", *, volume=100):
    return {"symbol": symbol, "candles": [
        raw_bar(day, minute, volume) for day in (DAY1, DAY2) for minute in (30, 35)
    ]}


class Response:
    def __init__(self, body, status=200):
        self.content = (json.dumps(body, indent=3) + "\n").encode()
        self.status_code = status
        self.ok = 200 <= status < 300


class Client:
    def __init__(self, replies=None):
        self.replies = replies or {}
        self.calls = []
        self.closed = 0

    def price_history(self, symbol, **kwargs):
        self.calls.append((symbol, kwargs))
        reply = self.replies.get(symbol, Response(payload(symbol)))
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed += 1


class TestHistoryPayload(unittest.TestCase):
    def test_regular_session_filter_excludes_extra_days_and_extended_hours(self):
        data = payload()
        data["candles"] = [raw_bar(DAY1, 25)] + data["candles"] + [raw_bar(TARGET, 30)]
        bars = parse_historical_payload(data, symbol="AAA", sessions=CALENDAR.prior_sessions)
        self.assertEqual(len(bars), 4)
        self.assertEqual({bar.start_et.date() for bar in bars}, {DAY1, DAY2})
        self.assertEqual(sum(bar.volume for bar in bars), 400)

    def test_missing_bar_remains_missing_and_empty_response_stays_empty(self):
        data = payload()
        data["candles"].pop(1)
        bars = parse_historical_payload(data, symbol="AAA", sessions=CALENDAR.prior_sessions)
        self.assertEqual(len(bars), 3)
        self.assertNotIn(at(DAY1, 9, 35), [bar.start_et for bar in bars])
        self.assertEqual(parse_historical_payload(
            {"symbol": "AAA", "candles": []}, symbol="AAA", sessions=CALENDAR.prior_sessions,
        ), ())

    def test_symbol_duplicate_order_and_invalid_fields_are_rejected(self):
        cases = []
        wrong = payload("BBB")
        cases.append(wrong)
        duplicate = payload()
        duplicate["candles"].insert(1, duplicate["candles"][0])
        cases.append(duplicate)
        unordered = payload()
        unordered["candles"].reverse()
        cases.append(unordered)
        for field, value in (("volume", -1), ("volume", True), ("open", float("nan")),
                             ("high", 1), ("datetime", "2026-11-25")):
            invalid = payload()
            invalid["candles"][0][field] = value
            cases.append(invalid)
        for data in cases:
            with self.subTest(data=data), self.assertRaises((TypeError, ValueError, RuntimeError)):
                parse_historical_payload(data, symbol="AAA", sessions=CALENDAR.prior_sessions)


class TestHistoryPreparation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_preparation(self, symbols=("AAA",), **kwargs):
        kwargs.setdefault("calendar_loader", lambda day: CALENDAR)
        kwargs.setdefault("now_factory", lambda: NOW)
        kwargs.setdefault("sleep", Mock())
        return prepare_volume_history(self.root, symbols, target_session=TARGET, **kwargs)

    def test_local_only_reports_missing_without_authentication(self):
        factory = Mock(side_effect=AssertionError("must not authenticate"))
        result = self.run_preparation(client_factory=factory)
        factory.assert_not_called()
        self.assertEqual(result["application_price_history_attempts"], 0)
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertEqual(result["rows"][0]["status"], "unavailable")
        self.assertEqual(result["rows"][0]["missing_history_sessions"], [str(DAY1), str(DAY2)])

    def test_fetch_preserves_raw_and_second_run_reuses_without_auth(self):
        response = Response(payload())
        client = Client({"AAA": response})
        factory = Mock(return_value=client)
        first = self.run_preparation(fetch_missing=True, client_factory=factory)
        self.assertEqual(first["result"], "READY")
        self.assertEqual(first["application_price_history_attempts"], 1)
        factory.assert_called_once_with()
        self.assertEqual(client.closed, 1)
        kwargs = client.calls[0][1]
        self.assertEqual(kwargs, {
            "periodType": "day", "frequencyType": "minute", "frequency": 5,
            "startDate": at(DAY1), "endDate": at(DAY2, 9, 40),
            "needExtendedHoursData": False, "needPreviousClose": False,
        })
        raw_files = [p for p in (self.root / "history" / "provider_data").rglob("*") if p.is_file()]
        self.assertTrue(any(path.read_bytes() == response.content for path in raw_files))
        before = {str(path): path.read_bytes() for path in raw_files}
        cached_factory = Mock(side_effect=AssertionError("cache hit must not authenticate"))
        second = self.run_preparation(fetch_missing=True, client_factory=cached_factory)
        self.assertEqual(second["result"], "READY")
        self.assertEqual(second["application_price_history_attempts"], 0)
        cached_factory.assert_not_called()
        self.assertEqual(before, {str(path): path.read_bytes() for path in raw_files})

    def test_budget_bounds_calls_and_keeps_per_symbol_missing_status(self):
        client = Client()
        result = self.run_preparation(("AAA", "BBB", "CCC"), fetch_missing=True,
                                      client_factory=lambda: client, max_requests=1)
        self.assertEqual([symbol for symbol, _ in client.calls], ["AAA"])
        self.assertEqual(result["application_price_history_attempts"], 1)
        self.assertEqual(result["ready_symbols"], 1)
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertEqual([row["acquisition"] for row in result["rows"]],
                         ["saved", "request_limit", "request_limit"])


    def test_borrowed_client_and_progress_preserve_completed_work_on_stop(self):
        client = Client()
        updates = []
        result = self.run_preparation(("AAA", "BBB", "CCC"), fetch_missing=True,
                                      client_factory=lambda: client, close_client=False,
                                      progress=updates.append, stop_requested=lambda: bool(updates))
        self.assertEqual([symbol for symbol, _ in client.calls], ["AAA"])
        self.assertEqual(client.closed, 0)
        self.assertEqual(result["result"], "INCOMPLETE")
        self.assertTrue(result["stopped"])
        self.assertEqual((result["ready_symbols"], result["processed_symbols"], result["deferred_symbols"]),
                         (1, 1, 2))
        self.assertEqual(updates[0]["application_price_history_attempts"], 1)
        self.assertEqual(updates[0]["ready_symbols"], 1)

    def test_stop_during_spacing_does_not_start_second_provider_call(self):
        client = Client()
        cancelled = []
        result = self.run_preparation(("AAA", "BBB"), fetch_missing=True,
            client_factory=lambda: client, sleep=lambda seconds: cancelled.append(seconds),
            stop_requested=lambda: bool(cancelled))
        self.assertEqual([symbol for symbol, _ in client.calls], ["AAA"])
        self.assertEqual(client.closed, 1)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["application_price_history_attempts"], 1)
        self.assertEqual(result["deferred_symbols"], 1)
        self.assertEqual(result["rows"][1]["acquisition"], "cancelled")

    def test_overlapping_preparation_rejected_before_client_factory(self):
        from mb_market_data.acquisition_health import operation_lock
        import subprocess, os
        key = "history-preparation:" + str(self.root.resolve()).casefold()
        # Same-thread Windows mutexes are recursive. Hold the OS lock in
        # another process, then verify preparation fails before authentication.
        script = ('from mb_market_data.acquisition_health import operation_lock; import sys; '
                  'm=operation_lock(sys.argv[1]); m.__enter__(); print("LOCKED",flush=True); '
                  'sys.stdin.read(); m.__exit__(None,None,None)')
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        proc = subprocess.Popen([sys.executable, "-B", "-c", script, key], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "LOCKED")
            factory = Mock(side_effect=AssertionError("no overlapping acquisition"))
            with self.assertRaises(ValueError):
                self.run_preparation(fetch_missing=True, client_factory=factory)
            factory.assert_not_called()
        finally:
            proc.communicate("", timeout=10)

    def test_known_gaps_do_not_starve_later_symbols_on_bounded_rerun(self):
        incomplete = payload("AAA")
        incomplete["candles"] = incomplete["candles"][:2]
        first_client = Client({"AAA": Response(incomplete)})
        first = self.run_preparation(("AAA", "BBB"), fetch_missing=True,
                                     client_factory=lambda: first_client, max_requests=1)
        self.assertEqual(first["rows"][0]["status"], "unavailable")
        next_client = Client()
        second = self.run_preparation(("AAA", "BBB"), fetch_missing=True,
                                      client_factory=lambda: next_client, max_requests=1)
        self.assertEqual([symbol for symbol, _ in next_client.calls], ["BBB"])
        self.assertEqual(second["rows"][0]["acquisition"], "known_coverage_gaps")
        self.assertEqual(second["rows"][0]["status"], "unavailable")
        self.assertEqual(second["rows"][1]["status"], "ready")
        self.assertEqual(second["rows"][0]["empty_history_sessions"], [str(DAY2)])
        self.assertEqual(second["rows"][0]["sparse_history_sessions"], [])

    def test_sparse_history_is_prepared_and_reused_without_provider_refresh(self):
        data = payload("AAA")
        data["candles"].pop(1)
        first = self.run_preparation(fetch_missing=True, client_factory=lambda: Client({"AAA": Response(data)}))
        self.assertEqual(first["result"], "READY")
        self.assertEqual(first["rows"][0]["sparse_history_sessions"], [str(DAY1)])
        self.assertEqual(first["rows"][0]["missing_history_sessions"], [])
        factory = Mock(side_effect=AssertionError("must reuse retained sparse history"))
        second = self.run_preparation(fetch_missing=True, client_factory=factory)
        self.assertEqual(second["result"], "READY")
        self.assertEqual(second["application_price_history_attempts"], 0)
        factory.assert_not_called()

    def test_request_failure_is_not_retried_and_batch_continues(self):
        client = Client({"AAA": TimeoutError("private transport detail")})
        sleep = Mock()
        result = self.run_preparation(("AAA", "BBB"), fetch_missing=True,
                                     client_factory=lambda: client, sleep=sleep)
        self.assertEqual([symbol for symbol, _ in client.calls], ["AAA", "BBB"])
        self.assertEqual(result["application_price_history_attempts"], 2)
        self.assertEqual(result["rows"][0]["acquisition"], "request_error")
        self.assertEqual(result["rows"][1]["status"], "ready")
        self.assertNotIn("private transport detail", json.dumps(result))
        sleep.assert_called_once_with(1.0)
        self.assertEqual(client.closed, 1)

    def test_authentication_failure_is_attempted_once_without_disclosing_payload(self):
        factory = Mock(side_effect=RuntimeError("SECRET_TOKEN"))
        result = self.run_preparation(("AAA", "BBB"), fetch_missing=True, client_factory=factory)
        factory.assert_called_once_with()
        self.assertEqual(result["application_price_history_attempts"], 0)
        self.assertTrue(all(row["acquisition"] == "authentication_error" for row in result["rows"]))
        self.assertNotIn("SECRET_TOKEN", json.dumps(result))

    def test_http_failure_and_bad_data_are_explicit_and_other_symbols_continue(self):
        invalid = payload("BBB")
        invalid["candles"][0]["volume"] = -2
        client = Client({"AAA": Response({}, status=429), "BBB": Response(invalid)})
        result = self.run_preparation(("AAA", "BBB", "CCC"), fetch_missing=True,
                                     client_factory=lambda: client)
        self.assertEqual(result["application_price_history_attempts"], 3)
        self.assertEqual(result["rows"][0]["acquisition_detail"], "Price-history HTTP 429")
        self.assertEqual(result["rows"][1]["status"], "error")
        self.assertEqual(result["rows"][1]["acquisition"], "validation_error")
        self.assertEqual(result["rows"][2]["status"], "ready")

    def test_refresh_is_explicit_and_can_replace_prior_source_values(self):
        self.run_preparation(fetch_missing=True, client_factory=Client)
        refreshed = Client({"AAA": Response(payload(volume=200))})
        result = self.run_preparation(fetch_missing=True, refresh_history=True,
                                     client_factory=lambda: refreshed,
                                     now_factory=lambda: NOW + timedelta(seconds=1))
        self.assertEqual(result["result"], "READY")
        self.assertEqual(result["application_price_history_attempts"], 1)
        self.assertEqual(result["rows"][0]["bars_received"], 4)
        self.assertEqual(len(refreshed.calls), 1)

    def test_zero_request_allowance_and_symbol_bound_do_not_claim_full_uni_ready(self):
        factory = Mock(side_effect=AssertionError("no request allowance"))
        result = self.run_preparation(("AAA", "BBB"), fetch_missing=True, max_requests=0,
                                     max_symbols=1, client_factory=factory)
        factory.assert_not_called()
        self.assertEqual(result["selected_symbols"], 1)
        self.assertEqual(result["deferred_symbols"], 1)
        self.assertEqual(result["result"], "INCOMPLETE")

    def test_incomplete_historical_session_rejected_before_auth_or_storage(self):
        factory = Mock()
        with self.assertRaisesRegex(ValueError, "not yet completed"):
            self.run_preparation(fetch_missing=True, client_factory=factory,
                                 now_factory=lambda: at(DAY2, 9, 35))
        factory.assert_not_called()
        self.assertFalse((self.root / "history").exists())

    def test_invalid_options_rejected_before_work(self):
        for options in ({"refresh_history": True}, {"max_requests": -1},
                        {"request_spacing_seconds": float("nan")}, {"max_symbols": 0}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.run_preparation(**options)
        self.assertFalse((self.root / "history").exists())


class TestHistoryPreparationCommand(unittest.TestCase):
    def test_default_cli_is_local_and_requires_explicit_refresh_fetch(self):
        args = command.parse_args([
            "--market-data-root", "/tmp/masterbot", "--target-session", str(TARGET),
            "--symbols", "MSFT", "NVDA",
        ])
        self.assertFalse(args.fetch_missing)
        self.assertEqual(args.max_requests, 5)
        self.assertEqual(args.request_spacing_seconds, 1.0)
        with redirect_stdout(io.StringIO()), patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                command.parse_args([
                    "--market-data-root", "/tmp/masterbot", "--target-session", str(TARGET),
                    "--symbols", "MSFT", "--refresh-history",
                ])

    def test_missing_calendar_dependency_has_actionable_error(self):
        with patch.dict(sys.modules, {"exchange_calendars": None}):
            with self.assertRaisesRegex(ValueError, "closeout-qa"):
                load_history_calendar(TARGET)

    def test_calendar_non_session_start_excludes_target_and_preserves_early_close(self):
        first = TARGET - timedelta(days=120)
        self.assertEqual(first.weekday(), 6)  # 2026-08-02 is a Sunday.
        labels = [datetime.combine(day, datetime.min.time()) for day in (
            date(2026, 8, 3), DAY1, DAY2, TARGET, date(2026, 12, 1),
        )]
        calendar = SimpleNamespace(
            sessions=labels,
            first_session=labels[0],
            is_session=lambda day: day == str(TARGET),
            session_open=lambda day: SimpleNamespace(to_pydatetime=lambda: at(date.fromisoformat(day))),
            session_close=lambda day: SimpleNamespace(to_pydatetime=lambda: at(
                date.fromisoformat(day), 13 if day == str(DAY2) else 16, 0,
            )),
            sessions_in_range=Mock(side_effect=AssertionError("Sunday precedes calendar.first_session")),
        )
        get_calendar = Mock(return_value=calendar)
        with patch.dict(sys.modules, {"exchange_calendars": SimpleNamespace(get_calendar=get_calendar)}):
            with patch("mb_market_data.history_preparation.version", return_value="4.13.2"):
                resolved = load_history_calendar(TARGET, lookback_sessions=2)
        get_calendar.assert_called_once_with("XNYS", start=str(first), end="2026-12-07")
        calendar.sessions_in_range.assert_not_called()
        self.assertEqual([session.day for session in resolved.prior_sessions], [DAY1, DAY2])
        self.assertEqual(resolved.prior_sessions[-1].closes_at, at(DAY2, 13, 0))
        self.assertEqual(resolved.target.day, TARGET)
        self.assertEqual(resolved.calendar_version, "XNYS/exchange_calendars/4.13.2")

    def test_main_reports_compact_result_without_importing_credentials(self):
        with patch.object(command, "prepare_volume_history", return_value={"result": "INCOMPLETE"}) as run:
            with patch.object(command.getpass, "getpass", side_effect=AssertionError("no password")):
                output = io.StringIO()
                with redirect_stdout(output):
                    status = command.main([
                        "--market-data-root", "/tmp/masterbot", "--target-session", str(TARGET),
                        "--symbols", "MSFT",
                    ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue()), {"result": "INCOMPLETE"})
        self.assertFalse(run.call_args.kwargs["fetch_missing"])


if __name__ == "__main__":
    unittest.main()
