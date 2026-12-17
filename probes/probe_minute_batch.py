"""Verify five fixed XNYS sessions and optionally archive up to three new files.

The two retained pilot files are mandatory. Only --fetch can unlock the
encrypted configuration and request missing dates. One GET per missing date.
"""
from __future__ import annotations

import argparse
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
import sys
import time

import probe_minute_s3 as s3
from mb_market_data import minute_archive as archive

DAYS = (date(2024, 12, 16), date(2025, 11, 28), date(2026, 12, 4),
        date(2026, 12, 7), date(2026, 12, 9))


def now():
    return datetime.now(UTC)


def plan(root: Path) -> list[date]:
    sessions = {s.day: s for s in archive.schedule(min(DAYS), max(DAYS), now())}
    if len(set(DAYS)) != len(DAYS) or any(d not in sessions or not sessions[d].due for d in DAYS):
        raise s3.Review("Check the XNYS dates and estimated publication times.")
    missing = []
    for day in DAYS:
        note = " | early close" if sessions[day].early_close else ""
        try:
            saved = archive.verified_dates(root, [day]).get(day)
        except Exception:
            raise s3.Review(f"{day} failed local verification. Inspect its file and receipt.") from None
        if saved is not None:
            print(f"VERIFIED  {day} | {saved['bytes']:,} bytes{note}", flush=True)
        elif day in archive.PILOTS:
            raise s3.Review(f"Missing retained pilot {day}. Check the archive root.")
        else:
            missing.append(day)
            print(f"MISSING   {day}{note}")
    if len(missing) > 3:
        raise s3.Review("More than three downloads would be required.")
    print(f"Verified {len(DAYS) - len(missing)}/{len(DAYS)} | Missing {len(missing)}")
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    parser.add_argument("--ecfg", type=Path, help="Encrypted configuration for the S3 key pair")
    parser.add_argument("--fetch", action="store_true", help="Archive missing trial dates")
    args = parser.parse_args(argv)
    phase = "calendar and existing archive verification"
    published = 0
    try:
        print(f"Massive minute batch | {args.archive_root}", flush=True)
        missing = plan(args.archive_root)
        if not args.fetch or not missing:
            mode = "PASS" if args.fetch else "PLAN_ONLY"
            print(f"{mode} | No credential access, provider requests or file writes.")
            return 0
        phase = "credential check"
        print(f"Up to {len(missing)} signed GETs, one at a time. No retries.", flush=True)
        access, secret = s3.unlock(s3.vault_path(args.ecfg))
        for day in missing:
            phase = f"{day} HTTPS GET"
            print(f"GET       {archive.object_key(day)}", flush=True)
            # Buffer only this compressed object, bounded by the transport limit.
            with BytesIO() as data:
                requested = now()
                started = time.monotonic()
                size, sha = s3.fetch_once(access, secret, day=day, sink=data)
                received = now()
                print(f"HTTP 200 | {size:,} bytes | {time.monotonic() - started:.2f} seconds")
                print(f"SHA-256   {sha}", flush=True)
                phase = f"{day} file validation and publication"
                data.seek(0)
                stats = archive.import_s3(args.archive_root, day, data, size, sha,
                                          archive.Transfer(requested, received))
            published += 1
            phase = f"{day} archive read-back"
            if archive.verified_dates(args.archive_root, [day]).get(day) != stats:
                raise s3.Review("Published data failed read-back.")
            print(f"VERIFIED  {day} | {stats['rows']:,} rows | {stats['tickers']:,} tickers"
                  f" | {stats['overnight_rows']:,} previous evening", flush=True)
        print(f"PASS | Verified {len(DAYS)}/{len(DAYS)} | Imported {published}"
              f" | Reused {len(DAYS) - published} | GETs {published}")
        return 0
    except s3.Review as exc:
        print(f"REVIEW | {phase} | {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print(f"Cancelled during {phase}.", file=sys.stderr)
    except Exception:
        # Never echo the vault, HTTP body, signed headers or raw exceptions.
        print(f"REVIEW | Failed during {phase}.", file=sys.stderr)
    print(f"Published this run {published}. Run the offline plan to check the archive.",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
