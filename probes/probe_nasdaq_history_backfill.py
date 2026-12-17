"""Isolated, paced historical Nasdaq RSS capture. Plan-only unless --fetch.
No production writes, membership commands, credentials or other providers.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import sys
import time
import uuid
import xml.etree.ElementTree as XML
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
UTC = timezone.utc
ET = ZoneInfo("America/New_York")
HOST = "www.nasdaqtrader.com"
WAIT = 61.0  # completion-to-start, including first request after restart
MAX_BYTES = 8 * 1024 * 1024
CONTRACT = "nasdaq-history-backfill-pilot-v1"
DAILY_START = date(2025, 12, 12)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    """Publish atomically on the same filesystem."""
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(value, f, indent=2, ensure_ascii=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def now():
    return datetime.now(UTC)


def date_range(first, last, *, today=None):
    if first > last or (last - first).days > 366:
        raise ValueError("Require an ascending range of at most 367 calendar dates")
    if last >= (today if today is not None else now().astimezone(ET).date()):
        raise ValueError("Only completed ET calendar dates are supported")
    return [first + timedelta(days=i) for i in range((last-first).days+1)]


def request_path(day):
    return "/rss.aspx?feed=tradehalts&haltdate=" + day.strftime("%m%d%Y")


def fetch(day):
    """Exactly one fixed-host HTTPS GET, no retry or redirect."""
    conn = http.client.HTTPSConnection(HOST, timeout=30)
    try:
        conn.request("GET", request_path(day), headers={
            "User-Agent": "mb_market_data historical halt pilot/1.0",
            "Accept": "application/rss+xml, application/xml, text/xml",
            "Accept-Encoding": "identity",
        })
        response = conn.getresponse()
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Oversized response")
        return response.status, raw
    finally:
        conn.close()


def episode_key(day, halt_date, halt_time, symbol):
    if datetime.strptime(halt_date, "%m/%d/%Y").date() != day:
        raise ValueError("Unexpected halt date")
    if not symbol.strip():
        raise ValueError("Missing symbol")
    halt = datetime.combine(day, datetime.strptime(halt_time,
                "%H:%M:%S.%f" if "." in halt_time else "%H:%M:%S").time(), tzinfo=ET)
    return symbol.strip().upper()+"@"+halt.astimezone(UTC).isoformat()


def key_statistics(keys):
    counts = Counter(keys)
    return dict(distinct_episodes=len(counts),
                duplicate_episode_rows=len(keys)-len(counts),
                duplicate_episode_groups=sum(n > 1 for n in counts.values()))


def parse(day, raw, received):
    # Reuse the existing parser, never the daily membership writer.
    from mb_market_data.nasdaq_halts import normalize_nasdaq_xml, parse_records
    raw.decode("utf-8-sig", errors="strict")
    root = XML.fromstring(normalize_nasdaq_xml(raw))
    channel = root.find("channel")
    if root.tag != "rss" or channel is None or channel.find("title") is None:
        raise ValueError("Not a recognizable RSS channel")
    if any("error" in tag.tag.lower() for tag in root.iter() if isinstance(tag.tag, str)):
        raise ValueError("RSS contains an error element")
    records = parse_records(raw, retrieved_at_et=received.astimezone(ET),
                            retrieval_mode="HISTORICAL")
    if len(records) != len(channel.findall("item")):
        raise ValueError("Parsed item count mismatch")
    # A historical response may include several reason codes or resumption
    # versions for one symbol/start. Keep every source row in source order.
    # Grouping is descriptive; it does not choose a canonical reason or infer
    # when any reported attribute became known.
    keys = [episode_key(day, r.halt_date, r.halt_time, r.symbol) for r in records]
    return [asdict(r) for r in records], keys


def check_attempt(attempt):
    if not isinstance(attempt, str) or len(attempt) != 32 or any(c not in "0123456789abcdef" for c in attempt):
        raise ValueError("Invalid attempt identifier")
    return attempt


def retained_duplicate_failure(root, day, attempt):
    """Read and verify a specific original HTTP-200 duplicate validation failure."""
    source = root / str(day) / check_attempt(attempt)
    receipt_bytes = (source/"receipt.json").read_bytes()
    receipt = json.loads(receipt_bytes)
    raw = (source/"raw.xml").read_bytes()
    if (receipt["contract"] != CONTRACT or receipt["requested_date"] != str(day)
            or receipt["attempt"] != attempt
            or receipt["url"] != "https://"+HOST+request_path(day)
            or receipt["status"] != "FAILED" or receipt["http_status"] != 200
            or receipt.get("error_type") != "ValueError"
            or receipt.get("error") != "Duplicate episode identity; inspect original XML"
            or receipt["raw_sha256"] != digest(raw)
            or receipt["raw_bytes"] != len(raw)):
        raise ValueError("Source is not a verified retained duplicate-identity failure")
    started = datetime.fromisoformat(receipt["started_at_utc"])
    received = datetime.fromisoformat(receipt["received_at_utc"])
    if started.utcoffset() is None or received.utcoffset() is None or received < started:
        raise ValueError("Invalid original acquisition timestamps")
    return receipt, raw, digest(receipt_bytes)


def completed(root, day, *, reparse=False):
    """Skip a date only when its committed capture and hashes verify."""
    folder = root / str(day)
    marker = folder / "complete.json"
    if not marker.exists():
        return None
    p = load(marker)
    attempt = check_attempt(p["attempt"])
    path = folder / attempt
    receipt = load(path / "receipt.json")
    raw = (path / "raw.xml").read_bytes()
    normalized = (path / "records.json").read_bytes()
    rows = json.loads(normalized)
    if (p["contract"] != CONTRACT or receipt["contract"] != CONTRACT
            or p["requested_date"] != str(day) or receipt["requested_date"] != str(day)
            or p["attempt"] != receipt["attempt"] or receipt["http_status"] != 200
            or receipt["url"] != "https://"+HOST+request_path(day)
            or receipt["status"] not in ("NONEMPTY_RESPONSE", "EMPTY_RESPONSE")
            or p["status"] != receipt["status"] or p["records"] != receipt["records"]
            or receipt["raw_sha256"] != digest(raw)
            or receipt["raw_bytes"] != len(raw)
            or receipt["records_sha256"] != digest(normalized)
            or not isinstance(rows, list) or len(rows) != receipt["records"]
            or (receipt["records"] == 0) != (receipt["status"] == "EMPTY_RESPONSE")):
        raise ValueError(f"Completed evidence failed verification: {day}")
    keys = [episode_key(day, r["halt_date"], r["halt_time"], r["symbol"]) for r in rows]
    stats = key_statistics(keys)
    for k, value in stats.items():
        # Old markers omitted distinct counts and old receipts omitted repeated
        # key counts. Their parser guaranteed one source row per identity.
        if (receipt.get(k, 0) != value or p.get(k, value if k=="distinct_episodes" else 0) != value):
            raise ValueError(f"Completed episode counts failed verification: {day}")
    if receipt.get("acquisition_mode") == "REPROCESSED_RETAINED_RESPONSE":
        original, original_raw, receipt_hash = retained_duplicate_failure(root, day, receipt["source_attempt"])
        if (receipt["source_receipt_sha256"] != receipt_hash or original_raw != raw
                or any(receipt[k] != original[k] for k in ("started_at_utc","received_at_utc","http_status"))
                or receipt.get("network_requests") != 0):
            raise ValueError(f"Recovered source evidence failed verification: {day}")
    elif "source_attempt" in receipt:
        raise ValueError("Unexpected recovery provenance")
    if reparse:
        received = datetime.fromisoformat(receipt["received_at_utc"])
        if received.utcoffset() != timedelta(0):
            raise ValueError(f"Expected a UTC receipt timestamp for {day}")
        original_rows, _ = parse(day, raw, received)
        if original_rows != rows:
            raise ValueError(f"Stored rows differ from the original XML for {day}")
    return {**p, **stats}


def publish_capture(folder, receipt, rows, keys):
    if len(rows) != len(keys):
        raise ValueError("Source row/key count mismatch")
    write_json(folder/"records.json", rows)
    receipt.update(status="NONEMPTY_RESPONSE" if rows else "EMPTY_RESPONSE",
                   records=len(rows), **key_statistics(keys),
                   records_sha256=digest((folder/"records.json").read_bytes()))
    write_json(folder/"receipt.json", receipt)
    marker = {k:receipt[k] for k in ("contract","requested_date","attempt","status","records",
                    "distinct_episodes","duplicate_episode_rows","duplicate_episode_groups")}
    write_json(folder.parent/"complete.json", marker)
    print(f'{receipt["requested_date"]}: {receipt["status"]}, {len(rows)} source rows, '
          f'{receipt["distinct_episodes"]} episode identities, '
          f'{receipt["duplicate_episode_rows"]} repeated-key rows', flush=True)
    return marker


def acquire(root, day, *, fetcher=fetch, parser=parse, clock=now, pause=time.sleep):
    """Retain each attempt; publish completion only after validation."""
    attempt = uuid.uuid4().hex
    folder = root / str(day) / attempt
    folder.mkdir(parents=True, exist_ok=False)
    receipt = dict(contract=CONTRACT, requested_date=str(day), attempt=attempt,
                   url="https://"+HOST+request_path(day), status="WAITING",
                   availability="retrospective_not_contemporaneous")
    write_json(folder/"receipt.json", receipt)
    print(f"{day}: waiting {WAIT:.0f}s before request", flush=True)
    try:
        pause(WAIT)
        receipt.update(status="REQUEST_STARTED", started_at_utc=clock().isoformat())
        write_json(folder/"receipt.json", receipt)
        status, raw = fetcher(day)
        received = clock()
        receipt.update(http_status=status, received_at_utc=received.isoformat(),
                       raw_sha256=digest(raw), raw_bytes=len(raw))
        with (folder/"raw.xml").open("xb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if status != 200:
            raise ValueError(f"HTTP status {status}")
        rows, keys = parser(day, raw, received)
        return publish_capture(folder, receipt, rows, keys)
    except BaseException as exc:
        # Preserve a completed capture if interrupted after marker publication.
        if not (folder.parent/"complete.json").exists():
            receipt.update(status="INTERRUPTED" if isinstance(exc, KeyboardInterrupt) else "FAILED",
                           error_type=type(exc).__name__, error=str(exc),
                           failure_at_utc=clock().isoformat())
            write_json(folder/"receipt.json", receipt)
        raise


def plan(root, dates):
    done, pending = [], []
    for day in dates:
        p = completed(root, day)
        if p is None:
            pending.append(day)
        else:
            done.append(p)
    return done, pending


@contextmanager
def archive_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    lock = root/"backfill.lock"
    # A hard-killed process leaves a lock for explicit operator review.
    with lock.open("x", encoding="utf-8") as f:
        f.write(f"pid={os.getpid()} started={now().isoformat()}\n")
    try:
        yield
    finally:
        lock.unlink()


def recover(root, day, source_attempt, *, clock=now):
    """Complete a known duplicate-identity failure offline, preserving both attempts."""
    with archive_lock(root):
        if completed(root, day) is not None:
            raise ValueError("Date already completed; refusing to replace evidence")
        original, raw, receipt_hash = retained_duplicate_failure(root, day, source_attempt)
        rows, keys = parse(day, raw, datetime.fromisoformat(original["received_at_utc"]))
        if not key_statistics(keys)["duplicate_episode_rows"]:
            raise ValueError("Original duplicate finding not reproduced")
        attempt = uuid.uuid4().hex
        folder = root / str(day) / attempt
        folder.mkdir(parents=True, exist_ok=False)
        receipt = dict(contract=CONTRACT, requested_date=str(day), attempt=attempt,
                       url=original["url"], status="REPROCESSING",
                       availability="retrospective_not_contemporaneous",
                       acquisition_mode="REPROCESSED_RETAINED_RESPONSE",
                       source_attempt=source_attempt, source_receipt_sha256=receipt_hash,
                       started_at_utc=original["started_at_utc"],
                       received_at_utc=original["received_at_utc"],
                       http_status=200, raw_sha256=digest(raw), raw_bytes=len(raw),
                       processed_at_utc=clock().isoformat(), network_requests=0)
        write_json(folder/"receipt.json", receipt)
        with (folder/"raw.xml").open("xb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        marker = publish_capture(folder, receipt, rows, keys)
        completed(root, day)
        return dict(result="RECOVERED_LOCAL", **marker, source_attempt=source_attempt,
                    network_requests=0)


def run(root, dates, budget, *, fetcher=fetch, parser=parse, pause=time.sleep):
    if not 1 <= budget <= 367:
        raise ValueError("Require request budget 1..367")
    if dates != sorted(set(dates)):
        raise ValueError("Dates must be unique and oldest first")
    with archive_lock(root):
        _, pending = plan(root, dates)
        for day in pending[:budget]:
            acquire(root, day, fetcher=fetcher, parser=parser, pause=pause)
        done, remaining = plan(root, dates)
        return dict(status="COMPLETE_QUERIES" if not remaining else "PARTIAL",
                    requested_dates=len(dates), verified_completed_queries=len(done),
                    nonempty_responses=sum(p["status"]=="NONEMPTY_RESPONSE" for p in done),
                    empty_responses=sum(p["status"]=="EMPTY_RESPONSE" for p in done),
                    episode_rows=sum(p["records"] for p in done),
                    distinct_episode_keys=sum(p["distinct_episodes"] for p in done),
                    duplicate_episode_rows=sum(p["duplicate_episode_rows"] for p in done),
                    duplicate_episode_groups=sum(p["duplicate_episode_groups"] for p in done),
                    remaining_dates=len(remaining),
                    next_date=str(remaining[0]) if remaining else None,
                    completeness_verified=False)


def catchup_start(today):
    """Local policy for automatic retrieval only. Keep all older captures."""
    try:
        return today.replace(year=today.year - 1)
    except ValueError:  # February 29 follows a non-leap year.
        return date(today.year - 1, 2, 28)


def daily_inventory(root, today):
    """Recheck the retained archive, including weekends and dates beyond the RSS lookback."""
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        raise ValueError("Choose the original Nasdaq history archive directory")
    done, pending = [], []
    for offset in range((today - DAILY_START).days):
        day = DAILY_START + timedelta(days=offset)
        folder = root / str(day)
        marker = folder / "complete.json"
        if (folder.is_symlink() or folder.is_junction() or marker.is_symlink()
                or (folder.exists() and not folder.is_dir())):
            raise ValueError(f"Unexpected archive path for {day}")
        try:
            saved = completed(root, day, reparse=True)
        except Exception as exc:
            raise ValueError(f"Check retained evidence for {day}: {exc}") from exc
        if saved is None:
            pending.append(day)
        else:
            done.append(saved)
    if not done:
        raise ValueError("No verified dates in this archive. Check --archive-root.")
    return done, pending


def daily(root, limit, *, download=False):
    # Freeze the end date once. The 367-date limit still applies to fixed ranges.
    today = now().astimezone(ET).date()
    oldest = catchup_start(today)
    done, pending = daily_inventory(root, today)
    selected = [day for day in pending if day >= oldest][:limit]
    requests = []

    def get(day):
        # The first request also waits 61 seconds. A boundary can pass while waiting.
        current = now().astimezone(ET).date()
        if not catchup_start(current) <= day < current:
            raise ValueError(f"{day} outside current catch-up window. Run the preview again.")
        requests.append(day)
        return fetch(day)

    status = "PLAN_ONLY"
    if download:
        if selected:
            # run() takes the existing writer lock and rechecks the selected dates.
            run(root, selected, limit, fetcher=get, pause=time.sleep)
            done, pending = daily_inventory(root, today)
        status = "PARTIAL" if pending else ("COMPLETE_QUERIES" if requests else "NO_WORK")
    eligible = [str(day) for day in pending if day >= oldest]
    held = [str(day) for day in pending if day < oldest]
    return dict(status=status, root=str(root), start=str(DAILY_START),
                through=str(today - timedelta(days=1)), requested_dates=len(done)+len(pending),
                verified_completed_queries=len(done), xml_reparsed=len(done),
                nonempty_responses=sum(d["records"] > 0 for d in done),
                empty_responses=sum(d["records"] == 0 for d in done),
                source_rows=sum(d["records"] for d in done),
                distinct_episode_keys=sum(d["distinct_episodes"] for d in done),
                duplicate_episode_rows=sum(d["duplicate_episode_rows"] for d in done),
                duplicate_episode_groups=sum(d["duplicate_episode_groups"] for d in done),
                pending_dates=len(pending), eligible_dates=len(eligible),
                older_gaps_for_review=held, next_dates=eligible[:5],
                selected_dates=[str(d) for d in selected], network_requests=len(requests),
                completeness_verified=False)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--daily", action="store_true",
                    help="Verify retained history through yesterday ET and plan missing calendar dates")
    ap.add_argument("--archive-root", type=Path,
                    help="Existing nasdaq-history-backfill folder, required with --daily only")
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--max-requests", type=int, help="1 to 367 requests. Defaults to one with --daily.")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--recover-attempt", help="Offline recovery of a retained duplicate-identity failure; start=end")
    ap.add_argument("--confirm-exclusive", action="store_true",
                    help="Operator confirms no other Nasdaq RSS clients are querying")
    args = ap.parse_args(argv)
    if args.daily:
        if args.archive_root is None or any(x is not None for x in
                                            (args.start, args.end, args.recover_attempt)):
            ap.error("--daily requires --archive-root and excludes fixed dates and recovery")
        if args.max_requests is None:
            args.max_requests = 1
        if not 1 <= args.max_requests <= 367:
            ap.error("--max-requests must be between 1 and 367")
    elif args.archive_root is not None or args.start is None or args.end is None:
        ap.error("Use --start and --end together, or --daily with --archive-root")
    if args.recover_attempt is not None and (args.fetch or args.max_requests is not None
            or args.confirm_exclusive or args.start != args.end):
        ap.error("--recover-attempt requires a single date and no acquisition flags")
    if args.fetch and (not args.confirm_exclusive or args.max_requests is None
                       or not 1 <= args.max_requests <= 367):
        ap.error("--fetch requires --confirm-exclusive and --max-requests 1..367")
    root = ROOT/"output/nasdaq-history-backfill"
    try:
        if args.daily:
            result = daily(args.archive_root, args.max_requests, download=args.fetch)
            print(json.dumps(result, indent=2))
            return 1 if result["older_gaps_for_review"] else 0
        dates = date_range(args.start,args.end)
        if args.recover_attempt is not None:
            print(json.dumps(recover(root,dates[0],args.recover_attempt),indent=2))
            return 0
        if not args.fetch:
            done,pending = plan(root,dates)
            print(json.dumps(dict(status="PLAN_ONLY",root=str(root),requested_dates=len(dates),
                                  verified_completed_queries=len(done),pending_dates=len(pending),
                                  source_rows=sum(p["records"] for p in done),
                                  distinct_episode_keys=sum(p["distinct_episodes"] for p in done),
                                  duplicate_episode_rows=sum(p["duplicate_episode_rows"] for p in done),
                                  duplicate_episode_groups=sum(p["duplicate_episode_groups"] for p in done),
                                  next_dates=[str(d) for d in pending[:5]],network_requests=0),indent=2))
            return 0
        print(json.dumps(run(root,dates,args.max_requests),indent=2))
        return 0
    except KeyboardInterrupt:
        print("INTERRUPTED: rerun the same range to resume; inspect receipts.",flush=True)
        return 130
    except Exception as exc:
        print(f"STOPPED: {type(exc).__name__}: {exc}",file=sys.stderr,flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
