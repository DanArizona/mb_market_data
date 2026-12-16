"""Plan or fetch the oldest unarchived Massive minute files in a bounded XNYS range.

Offline by default. Use --fetch to add up to --max-files due sessions.
A repeat skips archived dates after checking receipts and compressed SHA-256.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from io import BytesIO
from pathlib import Path
import shutil
import sys
from time import monotonic

import probe_minute_s3 as s3
from mb_market_data import minute_archive as archive


def now() -> datetime:
    return datetime.now(UTC)


def clock(value: str) -> time:
    try:
        result = time.fromisoformat(value)
        if result.isoformat(timespec="minutes") == value and result.tzinfo is None:
            return result
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use HH:MM in 24-hour Eastern time.")


@dataclass(frozen=True)
class Plan:
    sessions: int
    archived: int
    due: int
    pending: tuple[date, ...]
    selected: tuple[date, ...]

    def totals(self, added: int = 0) -> str:
        return (f"Archived {self.archived + added}/{self.sessions}"
                f" | Due to download {self.due - added} | Pending {len(self.pending)}")


def plan(root: Path, start: date, through: date, limit: int, at: datetime) -> Plan:
    # Freeze eligibility once. A long run does not expand at the 11 ET cutoff.
    sessions = archive.schedule(start, through, at)
    due, pending = [], []
    archived = stored = 0
    for session in sessions:
        day = session.day
        try:
            stats = archive.verified_dates(root, [day], full=False).get(day)
        except Exception:
            raise s3.Review(f"{day} failed the local receipt or compressed file check.") from None
        if stats is not None:
            archived += 1
            stored += stats["bytes"]
            if archived % 50 == 0:
                print(f"Checked {archived} archived files through {day}...", flush=True)
        elif day in archive.PILOTS:
            raise s3.Review(f"Missing retained pilot {day}. Check the root and original import.")
        elif session.due:
            due.append(day)
        else:
            pending.append(day)
    selected = tuple(due[:limit])
    result = Plan(len(sessions), archived, len(due), tuple(pending), selected)
    print(f"XNYS {sessions[0].day} through {sessions[-1].day} | {result.totals()}")
    print(f"Existing originals | Receipt and SHA-256 checks | {stored:,} bytes")
    if pending:
        print("Awaiting estimated publication  " + ", ".join(map(str, pending)))
    if selected:
        print(f"Selected {len(selected)} | {selected[0]} through {selected[-1]} | Oldest first")
        if len(selected) <= 12:
            print("Dates  " + ", ".join(map(str, selected)))
    else:
        print("Selected 0")
    return result


def check_space(root: Path) -> None:
    # Cover one maximum-size object plus its receipt and directory overhead.
    parent = next(p for p in (root, *root.parents) if p.exists())
    if shutil.disk_usage(parent).free < s3.LIMIT + 1024**2:
        raise s3.Review("Less than 65 MiB free at the archive location.")


def transfer(root: Path, day: date, access: str, secret: str, requested: datetime) -> dict:
    with BytesIO() as data:
        size, digest = s3.fetch_once(access, secret, day=day, sink=data)
        received = now()
        data.seek(0)
        try:
            stats = archive.import_s3(root, day, data, size, digest,
                                      archive.Transfer(requested, received))
        except Exception:
            raise s3.Review("Download failed validation or could not be saved.") from None
    # Staging already parsed every row. Reopen the published bytes and receipt.
    try:
        saved = archive.verified_dates(root, [day], full=False).get(day)
    except Exception:
        raise s3.Review("Could not verify the published file and receipt.") from None
    if saved != stats:
        raise s3.Review("Published file or receipt changed during read-back.")
    return stats


def fetch(args, work: Plan, deadline: datetime | None) -> int:
    done = downloaded = 0
    phase = "free space check"
    try:
        check_space(args.archive_root)
        if deadline is not None and now() >= deadline:
            print(f"PAUSED | Cutoff reached before unlock | {work.totals()}")
            return 3
        phase = "credential check"
        access, secret = s3.unlock(s3.vault_path(args.ecfg))
        started = monotonic()
        for day in work.selected:
            phase = str(day)
            check_space(args.archive_root)
            # Recheck the destination in case another process created it after planning.
            if archive.verified_dates(args.archive_root, [day], full=False):
                raise s3.Review("Destination changed. Run the plan again.")
            requested = now()
            if deadline is not None and requested >= deadline:
                print(f"PAUSED | Cutoff reached | Added {done} | {work.totals(done)}")
                return 3
            print(f"[{done + 1}/{len(work.selected)}] GET {day}", flush=True)
            stats = transfer(args.archive_root, day, access, secret, requested)
            done += 1
            downloaded += stats["bytes"]
            elapsed = monotonic() - started
            eta = elapsed * (len(work.selected) - done) / done
            print(f"  VERIFIED | {stats['bytes']:,} bytes | {stats['rows']:,} rows"
                  f" | {stats['tickers']:,} tickers | {stats['overnight_rows']:,} previous evening"
                  f" | Elapsed {elapsed:.1f}s | Est. remaining {eta / 60:.1f} min", flush=True)
        print(f"PASS | Added {done} | {downloaded:,} bytes | {work.totals(done)}")
        return 0
    except s3.Review as exc:
        print(f"REVIEW | {phase} | {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print(f"Cancelled during {phase}.", file=sys.stderr)
    except Exception:
        # No raw exceptions, decrypted fields, signed headers or server text.
        print(f"REVIEW | Failed during {phase}.", file=sys.stderr)
    print(f"Read back {done} new files. Run the offline plan before resuming.", file=sys.stderr)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    parser.add_argument("--start", type=date.fromisoformat, default=archive.START)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--max-files", type=int, required=True, help="1 to 500 new files per run")
    parser.add_argument("--stop-at-et", type=clock, metavar="HH:MM",
                        help="Stop starting requests at this Eastern time today")
    parser.add_argument("--ecfg", type=Path, help="Encrypted configuration for the S3 key pair")
    parser.add_argument("--fetch", action="store_true", help="Download the selected sessions")
    args = parser.parse_args(argv)
    if not 1 <= args.max_files <= 500:
        parser.error("--max-files must be between 1 and 500")
    try:
        at = now().astimezone(archive.ET)
        print(f"Massive minute backfill | {at:%Y-%m-%d %H:%M} ET | {args.archive_root}", flush=True)
        deadline = None
        if args.stop_at_et is not None:
            local = datetime.combine(at.date(), args.stop_at_et, archive.ET)
            deadline = local.astimezone(UTC)
            print(f"Stop starting requests at {local:%Y-%m-%d %H:%M} ET")
        work = plan(args.archive_root, args.start, args.through, args.max_files, at)
        if not args.fetch or not work.selected:
            mode = "PLAN_ONLY" if not args.fetch else "NO_WORK"
            print(f"{mode} | No credential access, provider requests or file writes.")
            return 0
        print(f"At most {len(work.selected)} signed GETs. No automatic retries.", flush=True)
        return fetch(args, work, deadline)
    except s3.Review as exc:
        print(f"REVIEW | {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Cancelled during planning.", file=sys.stderr)
    except Exception:
        print("REVIEW | Check the archive root and XNYS range ending before today ET.",
              file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
