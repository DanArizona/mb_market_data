"""Source-backed historical volume curves and dated local reuse."""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from mb_market_data.history_stats import (
    DEFINITION_VERSION, PROVIDER, VOLUME_BASIS, HistoryRequest, HistoryStore,
    HistoryStoreError, SessionSpec,
)
from mb_market_data.observation_overlay import ET, OverlayCandle

UTC = timezone.utc
DAY = date(2026, 11, 27)
RECEIVED = datetime(2026, 11, 28, 12, tzinfo=UTC)


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET)


def session(day, close=(9, 40)):
    return SessionSpec(day, at(day, 9, 30), at(day, *close))


def request(symbol="TEST", *, prior=None, target=None):
    sessions = tuple(prior or (session(date(2026, 11, day)) for day in (23, 24, 25)))
    return HistoryRequest(symbol, target or session(DAY), sessions, "test-calendar-v1", len(sessions))


def bars_for(spec, volumes, symbol="TEST"):
    return tuple(OverlayCandle(symbol, spec.opens_at + timedelta(minutes=5 * index),
                               10, 11, 9, 10, volume)
                 for index, volume in enumerate(volumes))


def raw_for(bars, symbol="TEST"):
    return json.dumps({"symbol": symbol, "empty": not bars, "candles": [
        {"datetime": int(bar.start_et.timestamp() * 1000), "open": bar.open,
         "high": bar.high, "low": bar.low, "close": bar.close, "volume": bar.volume}
        for bar in bars
    ]}, indent=2).encode("utf-8")


class TestHistoryStats(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = HistoryStore(self.root)
        self.request = request()

    def tearDown(self):
        self.temporary.cleanup()

    def ingest(self, volumes=((100, 1), (2, 100), (3, 4)), *, req=None, received=RECEIVED,
               bars=None, sessions=None, **kwargs):
        req = req or self.request
        sessions = tuple(sessions or req.prior_sessions)
        bars = tuple(bars if bars is not None else (
            bar for spec, values in zip(sessions, volumes) for bar in bars_for(spec, values, req.symbol)
        ))
        return self.store.ingest(symbol=req.symbol, bars=bars, sessions=sessions,
                                 raw_payload=raw_for(bars, req.symbol), acquired_at_utc=received,
                                 request_metadata={"frequency": 5, "scope": "regular"},
                                 provider=req.provider, volume_basis=req.volume_basis, **kwargs)

    def prepare(self, req=None, **kwargs):
        return self.store.prepare(req or self.request, prepared_at_utc=RECEIVED + timedelta(minutes=1), **kwargs)

    def test_lookup_and_coverage_on_absent_store_create_nothing(self):
        self.assertIsNone(self.store.lookup("TEST", DAY, lookback_sessions=3))
        self.assertEqual(self.store.missing_sessions(self.request), self.request.prior_sessions)
        self.assertEqual(self.store.unacquired_sessions(self.request), self.request.prior_sessions)
        self.assertFalse((self.root / "history").exists())

    def test_median_is_of_daily_cumulative_sums_not_sum_of_bar_medians(self):
        self.ingest()
        baseline = self.prepare()
        self.assertEqual([point.median_volume for point in baseline.points], [3, 101])
        self.assertNotEqual(baseline.points[1].median_volume, 3 + 4)
        self.assertEqual(baseline.status, "ready")
        self.assertEqual(baseline.point_at(at(DAY, 9, 40)), baseline.points[1])

    def test_missing_bar_invalidates_that_and_later_boundaries_not_earlier(self):
        strict = replace(self.request, definition_version=1)
        self.ingest(volumes=((10, 20), (30,), (50, 60)))
        baseline = self.prepare(strict)
        self.assertEqual(baseline.status, "partial")
        self.assertEqual(baseline.points[0].median_volume, 30)
        self.assertIsNone(baseline.points[1].median_volume)
        self.assertEqual(baseline.points[1].contributing_sessions, 2)
        self.assertEqual(baseline.points[1].missing_sessions, (date(2026, 11, 24),))
        self.assertEqual(self.store.missing_sessions(strict), (strict.prior_sessions[1],))
        self.assertEqual(self.store.unacquired_sessions(self.request), ())

    def test_empty_return_is_captured_but_never_a_zero_day(self):
        self.ingest(bars=())
        baseline = self.prepare()
        self.assertEqual(self.store.unacquired_sessions(self.request), ())
        self.assertEqual(self.store.missing_sessions(self.request), self.request.prior_sessions)
        self.assertEqual(baseline.status, "unavailable")
        self.assertTrue(all(point.median_volume is None for point in baseline.points))

    def test_actual_returned_zero_volume_is_valid(self):
        self.ingest(volumes=((0, 0), (0, 0), (0, 0)))
        baseline = self.prepare()
        self.assertEqual(baseline.status, "ready")
        self.assertEqual([point.median_volume for point in baseline.points], [0, 0])

    def test_short_session_cumulative_total_carries_after_actual_close(self):
        prior = (session(date(2026, 11, 23), (9, 35)), *self.request.prior_sessions[1:])
        req = request(prior=prior)
        self.ingest(req=req, volumes=((10,), (5, 20), (7, 40)))
        baseline = self.prepare(req)
        self.assertEqual([point.median_volume for point in baseline.points], [7, 25])
        self.assertEqual(baseline.points[0].short_sessions, ())
        self.assertEqual(baseline.points[1].short_sessions, (prior[0].day,))
        self.assertEqual(baseline.points[1].contributing_sessions, 3)

    def test_repeated_preparation_reuses_generation_and_prepared_time(self):
        self.ingest()
        first = self.prepare()
        with patch.object(self.store, "_calculate", side_effect=AssertionError("Unexpected recomputation")):
            again = self.store.prepare(self.request, prepared_at_utc=RECEIVED + timedelta(days=1))
        self.assertEqual(first, again)
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM baselines").fetchone()[0], 1)

    def test_lookup_is_dated_symbol_provider_and_definition_specific(self):
        self.ingest()
        baseline = self.prepare()
        self.assertEqual(self.store.lookup("test", DAY, lookback_sessions=3), baseline)
        for arguments in (("OTHER", DAY, 3, PROVIDER, VOLUME_BASIS),
                          ("TEST", date(2026, 11, 30), 3, PROVIDER, VOLUME_BASIS),
                          ("TEST", DAY, 30, PROVIDER, VOLUME_BASIS),
                          ("TEST", DAY, 3, "Other", VOLUME_BASIS),
                          ("TEST", DAY, 3, PROVIDER, "other-basis")):
            symbol, day, lookback, provider, basis = arguments
            with self.subTest(arguments=arguments):
                self.assertIsNone(self.store.lookup(symbol, day, lookback_sessions=lookback,
                                                   provider=provider, volume_basis=basis))

    def test_revision_invalidates_old_baseline_without_deleting_old_evidence(self):
        original_source = self.ingest()
        original = self.prepare()
        replacement_source = self.ingest(volumes=((1000, 1000), (2000, 1000), (3000, 1000)),
                                         received=RECEIVED + timedelta(seconds=20))
        self.assertIsNone(self.store.lookup("TEST", DAY, lookback_sessions=3))
        revised = self.prepare()
        self.assertNotEqual(original.source_fingerprint, revised.source_fingerprint)
        self.assertEqual(revised.points[1].median_volume, 3000)
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM baselines").fetchone()[0], 2)
        self.assertNotEqual(original_source, replacement_source)

    def test_later_sparse_source_supersedes_old_complete_source(self):
        self.ingest()
        self.prepare()
        self.ingest(volumes=((10,), (20,), (30,)), received=RECEIVED + timedelta(seconds=20))
        revised = self.prepare()
        self.assertEqual(revised.points[0].median_volume, 20)
        self.assertEqual(revised.points[1].median_volume, 20)
        self.assertEqual(revised.status, "ready")
        self.assertEqual(revised.points[1].omitted_intervals, 3)

    def test_sparse_open_and_tail_preserve_strict_generation_and_raw_source(self):
        specs = self.request.prior_sessions
        bars = (bars_for(specs[0], (10, 20))[1],
                *bars_for(specs[1], (30,)),
                *bars_for(specs[2], (50, 60)))
        source_id = self.ingest(bars=bars)
        strict = replace(self.request, definition_version=1)
        old = self.prepare(strict)
        self.assertEqual(old.status, "unavailable")
        self.assertIsNone(self.store.lookup("TEST", DAY, lookback_sessions=3))
        new = self.prepare()
        self.assertEqual(new.definition_version, 2)
        self.assertNotEqual(new.request_key, old.request_key)
        self.assertEqual(new.source_ids, (source_id,))
        self.assertEqual([p.median_volume for p in new.points], [30, 30])
        self.assertEqual([(p.reported_intervals, p.omitted_intervals) for p in new.points], [(2, 1), (4, 2)])
        self.assertEqual(self.store.missing_sessions(self.request), ())
        self.assertEqual(self.store.lookup("TEST", DAY, lookback_sessions=3), new)
        self.assertEqual(self.store.lookup("TEST", DAY, lookback_sessions=3, definition_version=1), old)
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM baselines").fetchone()[0], 2)

    def test_one_empty_session_is_unknown_not_a_zero_day(self):
        self.ingest(volumes=((10,), (), (30,)))
        baseline = self.prepare()
        self.assertEqual(baseline.status, "unavailable")
        self.assertEqual(self.store.missing_sessions(self.request), (self.request.prior_sessions[1],))
        self.assertEqual(self.store.unacquired_sessions(self.request), ())
        self.assertEqual([p.contributing_sessions for p in baseline.points], [2, 2])
        self.assertTrue(all(p.median_volume is None for p in baseline.points))
        self.assertEqual(baseline.points[-1].omitted_intervals, 2)

    def test_older_receipt_import_does_not_supersede_newer_history(self):
        latest_source = self.ingest(received=RECEIVED + timedelta(seconds=10))
        baseline = self.prepare()
        self.ingest(volumes=((1, 1), (1, 1), (1, 1)), received=RECEIVED)
        self.assertEqual(self.store.lookup("TEST", DAY, lookback_sessions=3), baseline)
        self.assertEqual(baseline.source_ids, (latest_source,))

    def test_exact_reingest_deduplicates_source(self):
        first = self.ingest()
        self.assertEqual(self.ingest(), first)
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)

    def test_same_receipt_conflicting_sources_are_rejected(self):
        self.ingest()
        with self.assertRaisesRegex(HistoryStoreError, "same acquisition timestamp"):
            self.ingest(volumes=((2, 2), (3, 3), (4, 4)))

    def test_raw_payload_is_preserved_and_normalized_mismatch_rejected(self):
        source_id = self.ingest()
        raw_path = self.store.provider_data_root / source_id[:2] / source_id / "response.json"
        self.assertIn(b'\n  "symbol"', raw_path.read_bytes())
        bars = bars_for(self.request.prior_sessions[0], (10, 20))
        with self.assertRaisesRegex(HistoryStoreError, "does not match"):
            self.store.ingest(symbol="TEST", bars=bars, sessions=(self.request.prior_sessions[0],),
                              raw_payload=raw_for(bars_for(self.request.prior_sessions[0], (10, 99))),
                              acquired_at_utc=RECEIVED, request_metadata={})

    def test_current_and_future_days_are_excluded_from_reference_request(self):
        for forbidden in (session(DAY), session(date(2026, 11, 30))):
            with self.subTest(day=forbidden.day), self.assertRaises(HistoryStoreError):
                replace(self.request, prior_sessions=(*self.request.prior_sessions[:2], forbidden))
        with self.assertRaises(HistoryStoreError):
            replace(self.request, prior_sessions=(self.request.prior_sessions[0],) * 3)
        with self.assertRaises(HistoryStoreError):
            replace(self.request, prior_sessions=tuple(reversed(self.request.prior_sessions)))

    def test_future_uncompleted_day_cannot_be_ingested_or_prepared(self):
        with self.assertRaisesRegex(HistoryStoreError, "closed"):
            self.ingest(received=at(date(2026, 11, 25), 9, 35))
        with self.assertRaisesRegex(HistoryStoreError, "not completed"):
            self.store.prepare(self.request, prepared_at_utc=at(date(2026, 11, 25), 9, 35))

    def test_request_identity_includes_schedule_calendar_parameters_and_basis(self):
        variants = [replace(self.request, calendar_version="new-calendar"),
                    replace(self.request, provider="Other"),
                    replace(self.request, volume_basis="different"),
                    replace(self.request, target=session(DAY, (9, 45))),
                    replace(self.request, prior_sessions=(session(date(2026, 11, 23), (9, 35)),
                                                         *self.request.prior_sessions[1:]))]
        self.assertEqual(len({self.request.request_key, *(item.request_key for item in variants)}), 6)

    def test_changed_calendar_does_not_reinterpret_old_normalization(self):
        self.ingest()
        changed = replace(self.request, prior_sessions=(session(date(2026, 11, 23), (9, 35)),
                                                        *self.request.prior_sessions[1:]))
        self.assertEqual(self.store.unacquired_sessions(changed), (changed.prior_sessions[0],))
        baseline = self.prepare(changed)
        self.assertTrue(all(point.median_volume is None for point in baseline.points))

    def test_latest_raw_corruption_is_not_hidden_by_older_data_or_ram_cache(self):
        self.ingest()
        self.prepare()
        source_id = self.ingest(volumes=((1, 2), (3, 4), (5, 6)), received=RECEIVED + timedelta(seconds=20))
        self.prepare()
        self.assertIsNotNone(self.store.lookup("TEST", DAY, lookback_sessions=3))
        raw_path = self.store.provider_data_root / source_id[:2] / source_id / "response.json"
        raw_path.write_bytes(b"broken")
        with self.assertRaisesRegex(HistoryStoreError, "content hash"):
            self.store.lookup("TEST", DAY, lookback_sessions=3)
        self.assertEqual(self.store.unacquired_sessions(self.request), self.request.prior_sessions)

    def test_provider_extras_are_ignored_but_duplicates_of_selected_bars_rejected(self):
        bars = bars_for(self.request.prior_sessions[0], (10, 20))
        extra = bars_for(session(date(2026, 11, 20)), (100,))
        self.store.ingest(symbol="TEST", bars=bars, sessions=(self.request.prior_sessions[0],),
                          raw_payload=raw_for(extra + bars), acquired_at_utc=RECEIVED, request_metadata={})
        with self.assertRaisesRegex(HistoryStoreError, "duplicate"):
            self.store.ingest(symbol="TEST", bars=bars, sessions=(self.request.prior_sessions[0],),
                              raw_payload=raw_for(bars + bars[:1]), acquired_at_utc=RECEIVED,
                              request_metadata={})

    def test_whole_hour_short_day_and_dst_use_eastern_time_of_day(self):
        before_dst = session(date(2026, 10, 30), (13, 0))
        after_dst = session(date(2026, 11, 2), (16, 0))
        target = session(DAY, (13, 0))
        req = request(prior=(before_dst, after_dst), target=target)
        self.ingest(req=req, volumes=((1,) * 42, (3,) * 78))
        baseline = self.prepare(req)
        self.assertEqual(baseline.point_at(at(DAY, 10)).median_volume, 12)
        self.assertEqual(baseline.point_at(at(DAY, 13)).median_volume, 84)
        self.assertIsNone(baseline.point_at(at(DAY, 13, 5)))
        self.assertIsNone(baseline.point_at(at(date(2026, 11, 30), 10)))

    def test_unavailable_preparation_persists_coverage_then_invalidates_when_filled(self):
        baseline = self.prepare()
        self.assertEqual(baseline.status, "unavailable")
        self.assertEqual(self.store.lookup("TEST", DAY, lookback_sessions=3), baseline)
        self.ingest()
        self.assertIsNone(self.store.lookup("TEST", DAY, lookback_sessions=3))
        self.assertEqual(self.prepare().status, "ready")

    def test_inconsistent_saved_median_does_not_pass_lookup(self):
        self.ingest()
        self.prepare()
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            payload = json.loads(connection.execute("SELECT payload_json FROM baselines").fetchone()[0])
            payload["baseline"]["points"][0]["median_volume"] = -4
            connection.execute("UPDATE baselines SET payload_json=?", (json.dumps(payload),))
        with self.assertRaisesRegex(HistoryStoreError, "checksum"):
            self.store.lookup("TEST", DAY, lookback_sessions=3)

    def test_reference_cannot_claim_preparation_before_source_receipt(self):
        self.ingest()
        with self.assertRaisesRegex(HistoryStoreError, "selected source receipt"):
            self.store.prepare(self.request, prepared_at_utc=RECEIVED - timedelta(seconds=1))
        self.prepare()
        with self.assertRaisesRegex(HistoryStoreError, "saved reference generation"):
            self.store.prepare(self.request, prepared_at_utc=RECEIVED + timedelta(seconds=1))

    def test_integral_float_provider_volume_and_timestamp_use_shared_normalization(self):
        bars = bars_for(self.request.prior_sessions[0], (10, 20))
        payload = json.loads(raw_for(bars))
        for item in payload["candles"]:
            item["datetime"] = float(item["datetime"])
            item["volume"] = float(item["volume"])
        self.store.ingest(symbol="TEST", bars=bars, sessions=(self.request.prior_sessions[0],),
                          raw_payload=json.dumps(payload).encode(), acquired_at_utc=RECEIVED,
                          request_metadata={})
        self.assertEqual(len(self.store.missing_sessions(self.request)), 2)


if __name__ == "__main__":
    unittest.main()
