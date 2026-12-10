"""Foreground attended acquisition service for one finished historical session.

Start explicitly with a total request budget. One lazy authenticated client,
latest fresh selected-symbol intent only, no application retry, 12-second
minimum spacing. Ctrl+C closes the client. No daily controller writes.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import getpass
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))

from acquire_historical_overlay_ohlcv import completed_reader, destination, run
from mb_market_data.acquisition_health import operation_lock
from mb_market_data.overlay_historical_service import HistoricalServiceChannel, now_utc
from mb_market_data.overlay_session_catalog import inspect_session

MIN_SPACING_SECONDS=12.0


def listed_symbols(journal,day):
    """Do not trust an arbitrary local intent as proof of journal membership."""
    with closing(sqlite3.connect(Path(journal).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        return {row[0] for row in db.execute(
            "SELECT DISTINCT symbol FROM sampling_channel_member WHERE session_date=?",(str(day),))}


class SelectionChanged(RuntimeError):
    pass


class HistoricalAcquisitionService:
    def __init__(self,reader,channel,allowed_symbols,max_requests,client_factory,
                 *,monotonic=time.monotonic):
        if type(max_requests) is not int or not 1<=max_requests<=20:
            raise ValueError("Historical acquisition budget must be 1 through 20")
        self.reader,self.channel=reader,channel
        self.allowed=set(allowed_symbols)
        self.max_requests=max_requests
        self.client_factory=client_factory
        self.monotonic=monotonic
        self.run_id=uuid4().hex
        self.client=None
        self.used=0
        self.next_attempt=0.0
        self.results={}
        self.terminal=None

    def status(self,state,symbol=None):
        self.channel.write_status(self.run_id,state,processing_symbol=symbol,
                requests_used=self.used,max_requests=self.max_requests,
                minimum_spacing_seconds=MIN_SPACING_SECONDS,results=self.results)

    def tick(self):
        if self.terminal is not None:
            return False
        symbol=self.channel.selected(self.run_id)
        if symbol is None or symbol in self.results:
            self.status("READY")
            return True
        if symbol not in self.allowed:
            self.results[symbol]={"status":"NOT_LISTED_IN_JOURNAL"}
            self.status("READY")
            return True
        try:
            before=run(self.reader,symbol,market_data_root=self.channel.data,
                       clock=self.channel.clock)
        except Exception as error:
            self.results[symbol]={"status":"PREFLIGHT_ERROR","error_type":type(error).__name__}
            self.status("READY")
            return True
        if not before["request_needed"]:
            self.results[symbol]={"status":"REUSE_EXISTING","application_price_history_attempts":0}
            self.status("READY")
            return True
        if self.used>=self.max_requests:
            self.terminal="BUDGET_EXHAUSTED"
            self.status(self.terminal)
            return False
        if self.monotonic()<self.next_attempt:
            self.status("WAITING_PACE",symbol)
            return True
        if self.client is None:
            self.status("AUTHENTICATING",symbol)
            try:
                self.client=self.client_factory()
            except Exception as error:
                self.results[symbol]={"status":"AUTHENTICATION_ERROR","error_type":type(error).__name__}
                self.terminal="FAILED"
                self.status(self.terminal)
                return False
        # A user may switch symbols or close the viewer while at the password
        # prompt. Recheck immediately before the acquisition's own local gate.
        if self.channel.selected(self.run_id)!=symbol:
            self.status("READY")
            return True

        def selected_client():
            if self.channel.selected(self.run_id)!=symbol:
                raise SelectionChanged("Selection expired or changed")
            return self.client

        self.status("ACQUIRING",symbol)
        started=self.monotonic()
        report=run(self.reader,symbol,market_data_root=self.channel.data,fetch=True,
                   client_factory=selected_client,clock=self.channel.clock,close_client=False)
        attempts=report["application_price_history_attempts"]
        self.used+=attempts
        if attempts:
            # Conservative spacing measured from completion: never faster
            # than 5 application requests in a rolling minute.
            self.next_attempt=max(started+MIN_SPACING_SECONDS,
                                  self.monotonic()+MIN_SPACING_SECONDS)
        if report.get("error_type")=="SelectionChanged" and not attempts:
            self.status("READY")
            return True
        self.results[symbol]={k:report[k] for k in ("status","application_price_history_attempts",
            "http_status","error_type","coverage_after","five_minute_candles_after")
            if k in report}
        if report["status"] not in ("SAVED","REUSE_EXISTING"):
            # Rate limit, auth, network and invalid payload all stop this
            # attended run. No repeated requests on an uncertain outcome.
            self.terminal="FAILED"
        elif self.used>=self.max_requests:
            self.terminal="BUDGET_EXHAUSTED"
        self.status(self.terminal or "READY")
        return self.terminal is None

    def close(self):
        if self.client is not None:
            try:
                method=getattr(self.client,"close",None)
                if callable(method):method()
            finally:
                self.client=None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root",type=Path,required=True)
    parser.add_argument("--historical-evidence-root",type=Path,required=True)
    parser.add_argument("--session-date",type=date.fromisoformat,required=True)
    parser.add_argument("--max-requests",type=int,required=True)
    parser.add_argument("--ecfg")
    parser.add_argument("--serve",action="store_true",required=True,
                        help="Explicit authorization of the bounded foreground service")
    args=parser.parse_args(argv)

    def authenticate():
        from acquire_observation_overlay_ohlcv import resolve_ecfg
        from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
        ecfg=resolve_ecfg(args.ecfg)
        password=getpass.getpass("Encrypted config password: ")
        try:
            return make_secure_schwab_client(ecfg,password,timeout=30,call_on_auth=console_auth_callback)
        finally:
            password=None

    try:
        reader=completed_reader(args.market_data_root,args.historical_evidence_root,args.session_date)
        if now_utc()<reader.closes:
            raise ValueError("Session has not completed")
        channel=HistoricalServiceChannel(reader.root,args.market_data_root,reader.day)
        matched=inspect_session(args.market_data_root,args.session_date)
        service=HistoricalAcquisitionService(reader,channel,
            listed_symbols(matched.journal_path,reader.day),args.max_requests,authenticate)
        # Exactly one service owner for this dated evidence channel.
        with operation_lock("historical-overlay-service:"+str(channel.root).casefold()):
            service.status("READY")
            print(f"Historical service READY: {reader.day}; maximum {args.max_requests} "
                  "application requests. Password requested only for first missing symbol. Ctrl+C stops.",
                  flush=True)
            try:
                while service.tick():
                    time.sleep(1)
            except KeyboardInterrupt:
                service.terminal="STOPPED"
            except Exception as error:
                service.terminal="FAILED"
                print("Historical service error:",type(error).__name__,file=sys.stderr)
            finally:
                try:
                    service.close()
                except Exception as error:
                    print("Client close error:",type(error).__name__,file=sys.stderr)
                service.status(service.terminal or "STOPPED")
            print(f"Historical service {service.terminal or 'STOPPED'}; "
                  f"{service.used}/{service.max_requests} application requests.",flush=True)
            return 2 if service.terminal=="FAILED" else 0
    except Exception as error:
        print("Historical service preflight failed:",type(error).__name__,file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
