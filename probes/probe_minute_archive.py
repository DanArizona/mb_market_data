"""Plan the Massive minute archive offline. Import only on an explicit import flag."""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data.minute_archive import ET, START, run


def main(argv=None):
    now = datetime.now(ET)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    parser.add_argument("--start", type=date.fromisoformat, default=START)
    parser.add_argument("--through", type=date.fromisoformat,
                        default=now.date() - timedelta(days=1), help="Default is yesterday ET")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pilot-root", type=Path, help="Retained pilot root above YYYY/MM")
    group.add_argument("--local-file", type=Path, help="One original YYYY-MM-DD.csv.gz")
    parser.add_argument("--import-pilots", action="store_true",
                        help="Copy the two existing pilots after both checks pass")
    parser.add_argument("--import-sha256", help="Import --local-file with this reviewed SHA-256")
    parser.add_argument("--json", action="store_true", help="Include individual object keys")
    args = parser.parse_args(argv)
    writing = args.import_pilots or args.import_sha256 is not None
    mode = "IMPORT" if writing else "PLAN_ONLY"
    try:
        report = run(args.archive_root, args.start, args.through, now,
                     pilot_root=args.pilot_root, import_pilots=args.import_pilots,
                     local_file=args.local_file, import_sha256=args.import_sha256)
    except (ValueError, TypeError, ImportError, OSError, EOFError, csv.Error, zlib.error) as exc:
        print(f"REVIEW | {type(exc).__name__} | {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(dict(mode=mode, archive=str(args.archive_root), as_of_et=now.isoformat(),
                              **report), indent=2))
        return 0
    print(f"Massive minute archive | {mode} | {now:%Y-%m-%d %H:%M ET}")
    print(f"Archive  {args.archive_root}")
    print(f"XNYS     {report['first']} through {report['last']} | "
          f"{report['sessions']} sessions including {report['early_closes']} early closes")
    for day, stats in report["inputs"].items():
        print(f"Input    {day} | {stats['rows']:,} rows | {stats['tickers']:,} tickers | "
              f"{stats['overnight_rows']:,} previous evening | {stats['bytes']:,} bytes")
        print(f"         SHA-256 {stats['sha256']}")
    if args.pilot_root is not None:
        print(f"Pilot hashes and file structure verified  {report['pilot_files']}/2")
    print(f"Archived and verified  {report['verified']} | Imported now  {report['imported']}")
    print(f"Unarchived past estimated publication time  {report['missing']}")
    if report["pending"]:
        print("Awaiting estimated publication  " + ", ".join(report["pending_dates"]))
    print(f"Due files still needed after counting checked inputs  {len(report['needed_keys'])}")
    print("No provider requests or credential access." if writing else
          "No files written, provider requests or credential access.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
