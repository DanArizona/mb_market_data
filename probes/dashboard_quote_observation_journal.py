"""Serve a local dashboard from one completed quote journal."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from threading import Event

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from mb_market_data.local_dashboard_server import LocalDashboardServer
from mb_market_data.polling_health_status import read_health_status
from mb_market_data.overlay_halts import (
    load_daily_nasdaq_halt_events,
    load_overlay_halt_intervals,
)
from mb_market_data.observation_overlay import (
    ET,
    ObservationOverlayProjector,
    load_observation_overlay_cache,
)
from mb_market_data.quote_dashboard import create_quote_dashboard
from mb_market_data.overlay_information import overlay_rows, polling_sections
from mb_market_data.indicator_session import (
    load_indicator_history_reader, load_indicator_session_bounds,
)
from mb_market_data.overlay_indexed_selection import IndexedOverlaySymbolSelection
from mb_market_data.overlay_live_tail import ReadOnlyJournalTail
from mb_market_data.overlay_live_ohlcv import LiveOHLCVReader
from mb_market_data.overlay_live_halts import LiveHaltEventsReader, live_halt_events_path
from mb_market_data.overlay_session_catalog import inspect_session
from mb_market_data.quote_dashboard_replay import (
    QuoteDashboardReplayController,
)
from mb_market_data.quote_journal_replay import QuoteJournalReplayReader


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Project a completed daily quote journal and serve its current "
            "state as a local Dash dashboard."
        )
    )
    parser.add_argument("database", type=Path, help="Daily .sqlite3 file")
    parser.add_argument(
        "--real-time-data-root", type=Path,
        help=(
            "Explicit daily-controller data root for read-only, committed "
            "Real Time mode; requires matching current ET session journal. "
            "Automatically follows this session's saved Nasdaq halt events."
        ),
    )
    parser.add_argument(
        "--real-time-ohlcv-root", type=Path,
        help=(
            "OPTIONAL read-only independent immutable live OHLCV evidence folder. "
            "Requires --real-time-data-root and --overlay-symbol. "
            "This viewer NEVER acquires candles, authenticates, or starts a client."
        ),
    )
    parser.add_argument(
        "--enable-ohlcv-selection",
        action="store_true",
        help=(
            "EXPERIMENTAL explicit opt-in, loopback only: write nonsecret "
            "selected-symbol capture intent to an OHLCV-enabled daily controller. "
            "Requires --real-time-data-root and --real-time-ohlcv-root. "
            "No provider calls from the viewer."
        ),
    )
    parser.add_argument(
        "--enable-manual-membership-actions",
        action="store_true",
        help=(
            "ATTENDED, EXPLICIT OPT-IN ONLY: expose Preview and Confirm for "
            "the existing daily membership worker. A confirmed action can "
            "change production membership. Never used by ordinary Real Time."
        ),
    )
    parser.add_argument("--polling-health-directory", type=Path,
                        help="Read-only monitor status folder; defaults to the journal's output/polling_health/SESSION_DATE")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Local interface to serve (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8050,
        help="Local port to serve (default: 8050)",
    )
    parser.add_argument(
        "--start-at-beginning",
        action="store_true",
        help=(
            "Open paused before the first event instead of displaying "
            "the completed final state"
        ),
    )
    parser.add_argument(
        "--observation-overlay-cache",
        type=Path,
        help=(
            "Validated immutable five-minute OHLCV cache for one symbol. "
            "When supplied, add the read-only Observation Overlay panel."
        ),
    )
    parser.add_argument(
        "--overlay-symbol",
        help=(
            "Enable a selected-symbol, read-only quote Overlay without a "
            "candle cache; adding a validated OHLCV cache later enables candles"
        ),
    )
    parser.add_argument("--historical-evidence-root",type=Path,
        help="Read-only dated one-minute experiment bundles and shared Nasdaq archive; completed historical journals only")
    parser.add_argument("--massive-rest-evidence",type=Path,
        help="Qualified single-day Massive REST evidence matching both mixed historical series")
    parser.add_argument("--stored-indicator-series",type=Path,action="append",default=[],
        help="Explicit completed offline indicator database (repeat for quote and candle); Historical only")
    parser.add_argument("--enable-historical-date-selection",action="store_true",
        help="Experimental calendar over validated completed historical sessions; loopback only")
    parser.add_argument("--enable-historical-acquisition",action="store_true",
        help="Loopback-only nonsecret symbol intent to a separately attended historical acquisition service")
    halts = parser.add_mutually_exclusive_group()
    halts.add_argument(
        "--nasdaq-halts-json",
        type=Path,
        help="Historical Nasdaq probe normalized.json for Overlay halt intervals",
    )
    halts.add_argument(
        "--nasdaq-daily-events-json",
        type=Path,
        help=(
            "daily_session/DATE/nasdaq/events.json for causally observed "
            "Nasdaq halt markers and intervals; follows updates in Real Time"
        ),
    )
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65_535:
        parser.error("--port must be between 1 and 65535")
    if args.real_time_data_root is not None and args.start_at_beginning:
        parser.error("--start-at-beginning is not supported for Real Time attachment")
    if args.real_time_ohlcv_root is not None and args.real_time_data_root is None:
        parser.error("Live OHLCV evidence requires an explicit Real Time attachment")
    if args.real_time_ohlcv_root is not None and not args.overlay_symbol:
        parser.error("Live OHLCV evidence requires a selected --overlay-symbol")
    if args.real_time_ohlcv_root is not None and args.observation_overlay_cache:
        parser.error("Live OHLCV root and fixed historical OHLCV cache cannot be combined")
    if args.enable_ohlcv_selection and (
        args.real_time_data_root is None or args.real_time_ohlcv_root is None
    ):
        parser.error("OHLCV selected-symbol publishing requires Real Time and its evidence root")
    if args.enable_ohlcv_selection and args.host != "127.0.0.1":
        parser.error("OHLCV selected-symbol publishing requires exact loopback")
    if args.enable_manual_membership_actions and args.real_time_data_root is None:
        parser.error("Manual actions require an explicit Real Time controller attachment")
    if args.enable_manual_membership_actions and args.host != "127.0.0.1":
        parser.error("Manual actions require exact loopback host 127.0.0.1")
    if args.historical_evidence_root is not None:
        if not args.overlay_symbol:
            parser.error("Historical evidence completion requires --overlay-symbol")
        if (args.real_time_data_root is not None or args.real_time_ohlcv_root is not None
                or args.observation_overlay_cache is not None
                or args.nasdaq_halts_json is not None or args.nasdaq_daily_events_json is not None):
            parser.error("Historical evidence completion is separate from Real Time and explicit legacy evidence inputs")
    if args.enable_historical_date_selection and (
        args.historical_evidence_root is None or args.host!="127.0.0.1"
        or args.real_time_data_root is not None or args.polling_health_directory is not None
    ):
        parser.error("Historical date selection requires dated historical evidence, default dated health paths and exact loopback")
    if args.enable_historical_acquisition and (
        args.historical_evidence_root is None or args.real_time_data_root is not None
        or args.host!="127.0.0.1"
    ):
        parser.error("Historical acquisition requires explicit historical evidence and exact loopback")
    if args.stored_indicator_series and (args.real_time_data_root is not None
            or args.enable_historical_acquisition or not (args.overlay_symbol or args.observation_overlay_cache)
            or args.host != "127.0.0.1"):
        parser.error("Completed stored indicator series require a read-only Historical Overlay on exact loopback")
    if args.massive_rest_evidence is not None and (
            not args.overlay_symbol or len(args.stored_indicator_series)!=2
            or args.real_time_data_root is not None or args.observation_overlay_cache is not None
            or args.historical_evidence_root is not None or args.enable_historical_date_selection
            or args.enable_historical_acquisition or args.host!="127.0.0.1"):
        parser.error("Massive REST chart requires an exact-symbol read-only Historical attachment and both stored indicator databases")
    if args.nasdaq_halts_json and not args.observation_overlay_cache:
        parser.error("--nasdaq-halts-json requires --observation-overlay-cache")
    if args.nasdaq_daily_events_json and not (
        args.observation_overlay_cache or args.overlay_symbol
    ):
        parser.error("--nasdaq-daily-events-json requires --overlay-symbol or --observation-overlay-cache")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print()
    print("MasterBot market-state dashboard")
    print("=" * 79)
    print(f"Journal          : {args.database}")
    print("Loading replay state...")
    started = time.perf_counter()
    stop_event = Event()

    def request_viewer_stop() -> None:
        """Browser Stop server targets only this local Overlay listener."""
        print(
            "VIEWER STOP REQUESTED: shutting down local Overlay server only; "
            "daily collection is independent.",
            flush=True,
        )
        stop_event.set()

    try:
        reader = QuoteJournalReplayReader(args.database)
        timeline = reader.timeline()
        stored_catalog = None
        massive_view = None
        if getattr(args,"massive_rest_evidence",None) is not None:
            from inspect_incremental_quote_engine import read_finished_plan
            from persist_mixed_indicator_series import load_session
            from mb_market_data.history_stats import SessionSpec
            from mb_market_data.indicator_inputs import HistoricalNormalizedCandleView
            from mb_market_data.overlay_stored_indicators import StoredIndicatorCatalog
            plan = args.database.resolve().parent.parent/"daily_session"/str(reader.session_date)/"plan.json"
            day,journal,bounds,_ = read_finished_plan(plan)
            if journal != args.database.resolve() or day != reader.session_date:
                raise ValueError("Massive historical attachment requires the exact finished journal")
            stored_catalog = StoredIndicatorCatalog(args.stored_indicator_series,journal=journal,
                session_date=day,bounds=bounds)
            snapshot = load_session(args.massive_rest_evidence,args.overlay_symbol.strip().upper(),
                                    SessionSpec(day,*bounds))
            stored_catalog.require_massive_chart_input(snapshot)
            massive_view = HistoricalNormalizedCandleView(snapshot)
        overlay_cache = (
            load_observation_overlay_cache(args.observation_overlay_cache)
            if args.observation_overlay_cache is not None
            else None
        )
        overlay_symbol = (
            overlay_cache.symbol if overlay_cache is not None
            else args.overlay_symbol.strip().upper() if args.overlay_symbol else None
        )
        if args.overlay_symbol and not args.overlay_symbol.strip():
            raise ValueError("--overlay-symbol must be nonblank")
        if overlay_cache is not None and args.overlay_symbol and (
            args.overlay_symbol.strip().upper() != overlay_cache.symbol
        ):
            raise ValueError("--overlay-symbol differs from OHLCV cache symbol")
        live_ohlcv_reader = (
            LiveOHLCVReader(
                args.real_time_ohlcv_root, session_date=reader.session_date
            )
            if args.real_time_ohlcv_root is not None else None
        )
        daily_halt_path = live_halt_events_path(
            args.real_time_data_root, session_date=reader.session_date,
            daily_events_path=args.nasdaq_daily_events_json,
            historical_halts_path=args.nasdaq_halts_json,
        )
        live_halt_reader = (
            LiveHaltEventsReader(daily_halt_path, session_date=reader.session_date)
            if daily_halt_path is not None and overlay_symbol else None
        )
        poll_seconds_by_run = reader.poll_seconds_by_run() if overlay_symbol else {}
        historical_reader = None
        historical_close = None
        # Optional historical evidence must not change legacy/live callers.
        historical_evidence_root = getattr(args, "historical_evidence_root", None)
        if historical_evidence_root is not None:
            from mb_market_data.overlay_historical_evidence import HistoricalEvidenceReader
            data_root = args.database.resolve().parent.parent.parent
            matched = inspect_session(data_root,reader.session_date)
            if (Path(matched.journal_path).resolve()!=args.database.resolve()
                    or matched.controller_phase_saved not in ("FINISHED","FINISHED_WITH_FINDINGS")):
                raise ValueError("Historical evidence completion requires a matched finished daily session")
            bounds = load_indicator_session_bounds(args.database,reader.session_date)
            if bounds is None:
                raise ValueError("Historical evidence completion needs matched regular session bounds")
            opens,historical_close = bounds
            saved_plan = json.loads(Path(matched.plan_path).read_text(encoding="utf-8"))
            saved_live_root = saved_plan.get("overlay_ohlcv_evidence_root")
            historical_reader = HistoricalEvidenceReader(historical_evidence_root,
                session_date=reader.session_date,opens=opens,closes=historical_close,
                daily_events_path=matched.nasdaq_events_path,
                market_data_root=data_root,live_ohlcv_root=saved_live_root)

        def make_overlay_projector(selected_symbol: str) -> ObservationOverlayProjector:
            """Use only the exact selected-symbol/date cache and halt evidence."""
            selected = selected_symbol.strip().upper()
            if historical_reader is not None:
                evidence = historical_reader.for_symbol(selected)
                return ObservationOverlayProjector(
                    cache=evidence.cache,symbol=selected,session_date=reader.session_date,
                    poll_seconds_by_run=poll_seconds_by_run,halt_intervals=evidence.daily_intervals,
                    historical_halt_intervals=evidence.completed_intervals,
                    historical_halt_anchors=evidence.anchors,
                    historical_close_et=historical_close,historical_evidence_note=evidence.note,
                )
            fixed_cache = (
                massive_view if massive_view is not None and massive_view.symbol == selected else
                overlay_cache if overlay_cache is not None and overlay_cache.symbol == selected else None
            )
            live_cache = (
                live_ohlcv_reader.latest(selected)
                if live_ohlcv_reader is not None else None
            )
            return ObservationOverlayProjector(
                cache=live_cache if live_cache is not None else fixed_cache,
                symbol=selected,
                session_date=reader.session_date,
                poll_seconds_by_run=poll_seconds_by_run,
                halt_intervals=(
                    load_overlay_halt_intervals(
                        args.nasdaq_halts_json,
                        symbol=selected,
                        session_date=reader.session_date,
                    )
                    if args.nasdaq_halts_json is not None
                    else live_halt_reader.latest(selected)
                    if live_halt_reader is not None
                    else load_daily_nasdaq_halt_events(
                        args.nasdaq_daily_events_json,
                        symbol=selected,
                        session_date=reader.session_date,
                    )
                    if args.nasdaq_daily_events_json is not None
                    else ()
                ),
            )

        overlay_projector_factory = (
            partial(make_overlay_projector, overlay_symbol)
            if overlay_symbol is not None else None
        )
        selected_index = (
            IndexedOverlaySymbolSelection(reader, make_overlay_projector)
            if overlay_symbol is not None else None
        )
        controller = QuoteDashboardReplayController(
            timeline=timeline,
            event_factory=reader.events,
            overlay_projector_factory=overlay_projector_factory,
            symbol_projector_factory=make_overlay_projector if overlay_symbol else None,
            indexed_symbol_projector_factory=selected_index,
            overlay_end_at_utc=(
                historical_close if historical_reader is not None else
                massive_view.request_end_et if massive_view is not None else
                overlay_cache.request_end_et if overlay_cache is not None else None
            ),
        )
        live_tail = None
        operator_actions = None
        ohlcv_selection_bridge = None
        last_ohlcv_selected = {"symbol": None}
        def request_ohlcv_symbol(symbol: str) -> None:
            if ohlcv_selection_bridge is None:
                raise RuntimeError("OHLCV symbol capture is not enabled")
            ohlcv_selection_bridge.publish(symbol)
            last_ohlcv_selected["symbol"] = symbol
        if args.real_time_data_root is not None:
            today_et = datetime.now(ET).date()
            if reader.session_date != today_et:
                raise ValueError(
                    "Real Time attachment requires today's ET journal: "
                    f"{reader.session_date} is not {today_et}"
                )
            matched = inspect_session(
                args.real_time_data_root, reader.session_date
            )
            if Path(matched.journal_path).resolve() != args.database.resolve():
                raise ValueError("Real Time controller plan/journal identity mismatch")
            if args.enable_ohlcv_selection:
                # Separate from manual Membership writer. Only a controller
                # started with the experimental OHLCV option has this plan.
                from mb_market_data.overlay_ohlcv_worker import OwnedOHLCVSelection
                plan_path = (
                    args.real_time_data_root / "output" / "daily_session"
                    / str(reader.session_date) / "plan.json"
                )
                owned_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                if owned_plan.get("overlay_ohlcv_enabled") is not True:
                    raise ValueError("Current daily controller was not launched with OHLCV")
                if Path(owned_plan["overlay_ohlcv_evidence_root"]).resolve() != (
                    args.real_time_ohlcv_root.resolve()
                ):
                    raise ValueError("OHLCV evidence folder differs from the controller plan")
                owner_receipt = json.loads(
                    (plan_path.parent / "owner.json").read_text(encoding="utf-8")
                )
                ohlcv_selection_bridge = OwnedOHLCVSelection(
                    owned_plan, owner_pid=owner_receipt["pid"],
                )
            controller.seek(datetime.now(timezone.utc))
            live_tail = ReadOnlyJournalTail(
                data_root=args.real_time_data_root,
                reader=reader, controller=controller,
                indexed_selection=selected_index,
            )
            if args.enable_manual_membership_actions:
                # Only this opt-in path imports the existing operator backend.
                # The read-only and Historical viewers never construct it.
                from mb_market_data.overlay_manual_membership import (
                    RealTimeMembershipOperator,
                )
                operator_actions = RealTimeMembershipOperator(
                    args.real_time_data_root, reader.session_date
                )
        elif not args.start_at_beginning:
            controller.finish()
        live_refresh = live_tail.refresh if live_tail is not None else None
        if live_tail is not None and (
            live_ohlcv_reader is not None or live_halt_reader is not None
        ):
            # The viewer reads only completed, immutable raw-backed bundles.
            # A separate producer owns any authenticated client / SDK calls.
            def refresh_with_live_evidence() -> tuple[int, str]:
                newly_committed, detail = live_tail.refresh()
                # Halts are independent of candle availability. In particular,
                # a new halt must appear while the same symbol stays selected,
                # even before the first completed candle has been acquired.
                if live_halt_reader is not None:
                    halt_changes, halt_detail = live_halt_reader.refresh(controller)
                    newly_committed += halt_changes
                    detail += " · " + halt_detail
                if live_ohlcv_reader is None:
                    return newly_committed, detail
                current = controller.snapshot().observation_overlay
                if current is None:
                    return newly_committed, detail + " · OHLCV: no symbol selected"
                if (
                    ohlcv_selection_bridge is not None
                    and last_ohlcv_selected["symbol"] != current.symbol
                ):
                    try:
                        # First refresh also arms the initial chart symbol.
                        # A future or stopped session cannot publish intent.
                        request_ohlcv_symbol(current.symbol)
                    except (OSError, ValueError, RuntimeError):
                        detail += " · OHLCV selection: no active authorized owner"
                cache = live_ohlcv_reader.latest(current.symbol)
                if cache is None:
                    return (
                        newly_committed,
                        detail + " · OHLCV: no independent completed-candle snapshot",
                    )
                changed = controller.install_live_ohlcv_cache(cache)
                label = (
                    f" · OHLCV: {len(cache.candles)} completed "
                    f"Schwab-format source-backed candles for {cache.symbol}, last received "
                    f"{cache.acquired_at_utc.isoformat()} UTC "
                    "(immutable read-only evidence, no client in viewer)"
                )
                return newly_committed + int(changed), detail + label
            live_refresh = refresh_with_live_evidence
        historical_refresh = None
        if getattr(args,"enable_historical_acquisition",False):
            if historical_reader is None or live_tail is not None or args.host!="127.0.0.1":
                raise ValueError("Historical acquisition requires completed historical loopback attachment")
            from mb_market_data.overlay_historical_service import HistoricalServiceChannel, HistoricalSelectionBridge
            channel = HistoricalServiceChannel(historical_reader.root,data_root,reader.session_date)
            bridge = HistoricalSelectionBridge(channel)
            historical_refresh = partial(bridge.tick,controller)
        replay = controller.snapshot()
        viewer_rows = overlay_rows(
            PROJECT_ROOT,
            [sys.executable, str(Path(__file__).resolve()), *argv] if argv is not None else None,
        )
        info_reader=lambda:[("Overlay",viewer_rows),*polling_sections(args.database,reader.session_date)]
        indicator_bounds=load_indicator_session_bounds(args.database,reader.session_date)
        baseline_reader=load_indicator_history_reader(args.database,reader.session_date)
        if getattr(args,"stored_indicator_series",None):
            if stored_catalog is None:
                from mb_market_data.overlay_stored_indicators import StoredIndicatorCatalog
                stored_catalog=StoredIndicatorCatalog(args.stored_indicator_series,journal=args.database,
                    session_date=reader.session_date,bounds=indicator_bounds)
            for description in stored_catalog.descriptions:
                print("Stored indicators: "+description,flush=True)
        health_reader=partial(read_health_status,
                args.polling_health_directory or args.database.parent.parent / "polling_health" / str(reader.session_date),
                journal=args.database,session_date=reader.session_date)
        historical_sessions=None
        if getattr(args,"enable_historical_date_selection",False):
            if historical_reader is None or live_tail is not None or args.host!="127.0.0.1":
                raise ValueError("Historical calendar requires completed historical loopback attachment")
            from mb_market_data.overlay_historical_sessions import (
                HistoricalSessionContext,HistoricalSessionSwitcher,finished_calendar,load_historical_context,
            )
            days,rejected=finished_calendar(data_root)
            initial=HistoricalSessionContext(reader.session_date,controller,indicator_bounds,
                info_reader,baseline_reader,health_reader,historical_refresh)
            def load_date(day,symbol):
                return load_historical_context(data_root,historical_reader.root,day,symbol,viewer_rows,
                    enable_acquisition=getattr(args,"enable_historical_acquisition",False))
            historical_sessions=HistoricalSessionSwitcher(initial,days,load_date)
            controller=historical_sessions
            info_reader=historical_sessions.information
            baseline_reader=historical_sessions.baseline
            health_reader=historical_sessions.health
            if historical_refresh is not None:
                historical_refresh=historical_sessions.refresh
            print(f"Historical calendar: {len(days)} completed sessions, {len(rejected)} rejected/excluded.",flush=True)
        app = create_quote_dashboard(
            controller,
            information_reader=info_reader,
            indicator_session_bounds=indicator_bounds,
            indicator_baseline_lookup=baseline_reader,
            stored_indicator_catalog=stored_catalog,
            request_server_stop=request_viewer_stop,
            live_mode=live_tail is not None,
            live_refresh=live_refresh,
            live_symbol_selection_sink=(
                request_ohlcv_symbol if ohlcv_selection_bridge is not None
                else None
            ),
            operator_actions=operator_actions,
            historical_refresh=historical_refresh,
            historical_sessions=historical_sessions,
            acquisition_health_reader=health_reader,
        )
        server = LocalDashboardServer(
            app.server,
            host=args.host,
            port=args.port,
            stop_event=stop_event,
        )
    except Exception as exc:
        print(f"Dashboard ERROR: {type(exc).__name__}: {exc}")
        return 2

    elapsed = time.perf_counter() - started
    url = f"http://{args.host}:{args.port}"
    print(f"Session date     : {reader.session_date.isoformat()}")
    if overlay_symbol is not None:
        print(f"OO symbol        : {overlay_symbol}")
    if massive_view is not None:
        print(f"OO candles       : Massive retained historical REST evidence ({len(massive_view.candles)} five-minute candles)")
    elif overlay_cache is not None:
        print(f"OO cache         : {args.observation_overlay_cache}")
    elif historical_reader is not None:
        print(f"Historical evidence root: {historical_reader.root}")
        if replay.observation_overlay is not None:
            print("OO historical    : "+replay.observation_overlay.historical_evidence_note)
    elif overlay_symbol is not None:
        print("OO candles       : none (quote-only historical replay)")
    if args.nasdaq_halts_json is not None:
        print(f"Nasdaq halts     : {args.nasdaq_halts_json}")
    if daily_halt_path is not None or args.nasdaq_daily_events_json is not None:
        print(f"Daily Nasdaq     : {daily_halt_path or args.nasdaq_daily_events_json}")
    print(f"Replay events    : {timeline.event_count:,}")
    print(
        "Initial position : "
        + (
            "live committed prefix (read-only)" if live_tail is not None
            else "beginning (paused)" if args.start_at_beginning else "end"
        )
    )
    print(f"Events projected : {replay.applied_event_count:,}")
    print(f"Load time        : {elapsed:.3f} seconds")
    print(f"Open in browser  : {url}")
    if live_tail is not None:
        print("Live tail         : committed additions every 5 seconds; no Schwab requests")
        print(
            "Operator controls : "
            + (
                "EXPLICITLY ENABLED · Preview/Confirm may queue production changes"
                if operator_actions is not None
                else "DISABLED · read-only"
            )
        )
        print("Controller phase  : saved evidence only; process liveness is NOT verified")
        if args.real_time_ohlcv_root is not None:
            print(f"Live OHLCV evidence: {args.real_time_ohlcv_root}")
            print("OHLCV source: independent immutable files only; no Schwab client in viewer")
            print(
                "OHLCV capture selection: "
                + ("EXPLICITLY ENABLED (nonsecret request only)"
                   if ohlcv_selection_bridge is not None else "DISABLED (read-only)")
            )
        print("Real Time read-only: Historical requires a separate viewer launch.")
    elif not args.start_at_beginning:
        print("Click Restart to return to the beginning of the session.")
    print("Use Stop server in the dashboard to close this viewer.")
    print()

    try:
        server.serve_until_stopped()
    except Exception as exc:
        print(f"Dashboard server ERROR: {type(exc).__name__}: {exc}")
        return 2
    else:
        print("Dashboard stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
