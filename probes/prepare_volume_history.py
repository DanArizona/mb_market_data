"""Prepare dated volume-history references locally; fetch only when requested."""
from __future__ import annotations

import argparse
from datetime import date
import getpass
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mb_market_data.history_preparation import prepare_volume_history
from mb_market_data.opening_hierarchy import load_opening_proposal


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--target-session", required=True, type=date.fromisoformat)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--symbols", nargs="+")
    selection.add_argument("--opening-proposal", type=Path)
    parser.add_argument("--fetch-missing", action="store_true",
                        help="Enable bounded API requests for sessions not previously acquired")
    parser.add_argument("--refresh-history", action="store_true",
                        help="Reacquire saved sessions to inspect provider revisions; requires --fetch-missing")
    parser.add_argument("--max-requests", type=int, default=5,
                        help="Application price_history call limit; SDK retry/token calls are not measured")
    parser.add_argument("--request-spacing-seconds", type=float, default=1.0)
    parser.add_argument("--max-symbols", type=int)
    parser.add_argument("--ecfg", type=Path)
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    if args.refresh_history and not args.fetch_missing:
        parser.error("--refresh-history requires --fetch-missing")
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    return args


def resolve_ecfg(explicit: Path | None) -> Path:
    if explicit is not None:
        path = explicit.expanduser()
        if not path.is_file():
            raise FileNotFoundError("The explicitly selected encrypted configuration does not exist")
        return path.resolve()
    candidates = []
    if os.environ.get("MB_SCHWAB_ECFG"):
        candidates.append(Path(os.environ["MB_SCHWAB_ECFG"]).expanduser())
    if os.environ.get("MB_VAULT"):
        candidates.append(Path(os.environ["MB_VAULT"]).expanduser() / "secure_schwabdev.ecfg")
    candidates.append(Path.cwd() / "secure_schwabdev.ecfg")
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise FileNotFoundError("No encrypted Schwab configuration found; supply --ecfg")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.opening_proposal is not None:
            opening = load_opening_proposal(args.opening_proposal)
            if opening.session_date != args.target_session:
                raise ValueError("Opening proposal session must match --target-session")
            symbols = opening.uni_symbols
        else:
            symbols = args.symbols

        def make_client():
            # This closure is never invoked for local-only preparation, a cache
            # hit, or a run with no remaining request allowance.
            from mb_tools.schwab_secure import console_auth_callback, make_secure_schwab_client
            ecfg = resolve_ecfg(args.ecfg)
            password = getpass.getpass("Encrypted config password: ")
            return make_secure_schwab_client(
                ecfg, password, timeout=args.timeout, call_on_auth=console_auth_callback,
            )

        report = prepare_volume_history(
            args.market_data_root, symbols, target_session=args.target_session,
            fetch_missing=args.fetch_missing, refresh_history=args.refresh_history,
            max_requests=args.max_requests, request_spacing_seconds=args.request_spacing_seconds,
            max_symbols=args.max_symbols, client_factory=make_client,
        )
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"result": "ERROR", "detail": f"{type(error).__name__}: {error}"}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["result"] == "READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
