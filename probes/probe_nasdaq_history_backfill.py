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
    keys = []
    for record in records:
        if datetime.strptime(record.halt_date, "%m/%d/%Y").date() != day:
            raise ValueError("Unexpected halt date")
        if not record.symbol.strip():
            raise ValueError("Missing symbol")
        halt = datetime.combine(day, datetime.strptime(record.halt_time,
                    "%H:%M:%S.%f" if "." in record.halt_time else "%H:%M:%S").time(), tzinfo=ET)
        keys.append(record.symbol.strip().upper()+"@"+halt.astimezone(UTC).isoformat())
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate episode identity; inspect original XML")
    return [asdict(r) for r in records], keys


def completed(root, day):
    """Skip a date only when its committed capture and hashes verify."""
    folder = root / str(day)
    marker = folder / "complete.json"
    if not marker.exists():
        return None
    p = load(marker)
    attempt = p["attempt"]
    if len(attempt) != 32 or any(c not in "0123456789abcdef" for c in attempt):
        raise ValueError("Invalid attempt identifier")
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
    return p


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
        write_json(folder/"records.json", rows)
        receipt.update(status="NONEMPTY_RESPONSE" if rows else "EMPTY_RESPONSE",
                       records=len(rows), distinct_episodes=len(set(keys)),
                       records_sha256=digest((folder/"records.json").read_bytes()))
        write_json(folder/"receipt.json", receipt)
        marker = {k:receipt[k] for k in ("contract","requested_date","attempt","status","records")}
        write_json(folder.parent/"complete.json", marker)
        print(f'{day}: {receipt["status"]}, {len(rows)} records', flush=True)
        return marker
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


def run(root, dates, budget, *, fetcher=fetch, parser=parse, pause=time.sleep):
    if not 1 <= budget <= 367:
        raise ValueError("Require request budget 1..367")
    if dates != sorted(set(dates)):
        raise ValueError("Dates must be unique and oldest first")
    root.mkdir(parents=True, exist_ok=True)
    lock = root/"backfill.lock"
    # A hard-killed process leaves a lock for explicit operator review.
    with lock.open("x", encoding="utf-8") as f:
        f.write(f"pid={os.getpid()} started={now().isoformat()}\n")
    try:
        _, pending = plan(root, dates)
        for day in pending[:budget]:
            acquire(root, day, fetcher=fetcher, parser=parser, pause=pause)
        done, remaining = plan(root, dates)
        return dict(status="COMPLETE_QUERIES" if not remaining else "PARTIAL",
                    requested_dates=len(dates), verified_completed_queries=len(done),
                    nonempty_responses=sum(p["status"]=="NONEMPTY_RESPONSE" for p in done),
                    empty_responses=sum(p["status"]=="EMPTY_RESPONSE" for p in done),
                    episode_rows=sum(p["records"] for p in done), remaining_dates=len(remaining),
                    next_date=str(remaining[0]) if remaining else None,
                    completeness_verified=False)
    finally:
        lock.unlink()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", required=True, type=date.fromisoformat)
    ap.add_argument("--end", required=True, type=date.fromisoformat)
    ap.add_argument("--max-requests", type=int)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--confirm-exclusive", action="store_true",
                    help="Operator confirms no other Nasdaq RSS clients are querying")
    args = ap.parse_args(argv)
    if args.fetch and (not args.confirm_exclusive or args.max_requests is None
                       or not 1 <= args.max_requests <= 367):
        ap.error("--fetch requires --confirm-exclusive and --max-requests 1..367")
    root = ROOT/"output/nasdaq-history-backfill"
    try:
        dates = date_range(args.start,args.end)
        if not args.fetch:
            done,pending = plan(root,dates)
            print(json.dumps(dict(status="PLAN_ONLY",root=str(root),requested_dates=len(dates),
                                  verified_completed_queries=len(done),pending_dates=len(pending),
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
