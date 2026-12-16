"""Offline XNYS coverage plan and lossless import of retained Massive minute files.

One immutable directory per trade date. A date counts as archived only after
checking the receipt and its compressed file. No network or credential path.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
START = date(2024, 12, 16)
OVERNIGHT_START = date(2026, 12, 7)
PREFIX = "us_stocks_sip/minute_aggs_v1"
CONTRACT = "massive-minute-archive-v1"
HEADER = ("ticker", "volume", "open", "close", "high", "low", "window_start", "transactions")
MINUTE_NS = 60_000_000_000
# Previously reviewed compressed bytes from the cohort and rollup pilots.
PILOTS = {
    date(2026, 12, 4): "f154fb018be73af98f0e0cb2b0423cb34cec6b0b17b300c6652015fcbef04a5e",
    date(2026, 12, 9): "76a167617d856254eb866c61aab6b0be1f3f61826ebd4673feb2140024dde226",
}


@dataclass(frozen=True)
class Session:
    day: date
    due: bool
    early_close: bool


def schedule(start: date, through: date, at: datetime) -> list[Session]:
    """The following day's 11 ET is a planning estimate, never proof of delivery."""
    import exchange_calendars as xcals

    if at.utcoffset() is None:
        raise ValueError("A timezone-aware clock is required")
    now = at.astimezone(ET)
    if not start <= through < now.date():
        raise ValueError("Choose an ascending range ending before today in New York")
    pad = timedelta(days=10)
    cal = xcals.get_calendar("XNYS", start=str(start - pad), end=str(through + pad))
    early = {s.date() for s in cal.early_closes}
    result = []
    for label in cal.sessions:
        day = label.date()
        if start <= day <= through:
            expected = datetime.combine(day + timedelta(days=1), time(11), ET)
            result.append(Session(day, now >= expected, day in early))
    if not result:
        raise ValueError("No XNYS sessions in this range")
    return result


def object_key(day: date) -> str:
    return f"{PREFIX}/{day:%Y/%m}/{day}.csv.gz"


def _bundle(archive: Path, day: date) -> Path:
    return archive / "massive" / PREFIX / f"{day:%Y/%m}" / str(day)


def _plain(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"Unexpected link or junction at {path}")


def _check_digest(path: Path, expected: str | None) -> str:
    _plain(path)
    if not path.is_file():
        raise ValueError(f"Missing minute file {path}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected is not None and digest != expected:
        raise ValueError(f"Compressed SHA-256 mismatch for {path.name}")
    return digest


def inspect_file(path: Path, day: date, expected_sha: str | None) -> dict:
    """Check the original compressed bytes and scan through the gzip trailer.

    This is structural validation. Keep prices and fractional volumes in
    their original representation for a separate normalization step.
    """
    digest = _check_digest(path, expected_sha)
    midnight = datetime.combine(day, time(), ET)
    midnight_ns = int(midnight.timestamp()) * 1_000_000_000
    start = midnight - timedelta(hours=3) if day >= OVERNIGHT_START else midnight
    lower = int(start.timestamp()) * 1_000_000_000
    # Apply the file's trade-date boundary. Market-hours filtering belongs
    # to consumers. Never drop extended-session rows from the archive.
    upper = int((start + timedelta(days=1)).timestamp()) * 1_000_000_000
    tickers = set()
    count = overnight = 0
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        if tuple(next(reader, ())) != HEADER:
            raise ValueError(f"{day} unexpected minute file header")
        for row in reader:
            if len(row) != len(HEADER) or not row[0].strip() or not row[6].isdecimal():
                raise ValueError(f"{day} malformed row {reader.line_num}")
            if not all(row[1:6]):
                raise ValueError(f"{day} missing OHLCV field at row {reader.line_num}")
            ns = int(row[6])
            if ns % MINUTE_NS or not lower <= ns < upper:
                raise ValueError(f"{day} invalid minute timestamp at row {reader.line_num}")
            tickers.add(row[0])
            count += 1
            overnight += ns < midnight_ns
    if not count:
        raise ValueError(f"{day} empty minute file")
    return dict(sha256=digest, bytes=path.stat().st_size, rows=count,
                tickers=len(tickers), overnight_rows=overnight)


def _receipt(day: date, stats: dict) -> dict:
    return dict(contract=CONTRACT, trade_date=str(day), provider="Massive",
                object_key=object_key(day), adjusted=False,
                origin="retained-pilot" if day in PILOTS else "reviewed-local-file",
                provider_received_at_utc=None, **stats)


def _verify(folder: Path, day: date) -> dict:
    _plain(folder)
    receipt = folder / "receipt.json"
    _plain(receipt)
    if not receipt.is_file():
        raise ValueError(f"{day} incomplete bundle, missing receipt")
    saved = json.loads(receipt.read_text(encoding="utf-8"))
    if not isinstance(saved, dict) or not isinstance(saved.get("imported_at_utc"), str):
        raise ValueError(f"{day} malformed receipt")
    stamp = datetime.fromisoformat(saved.pop("imported_at_utc"))
    stats = inspect_file(folder / f"{day}.csv.gz", day, PILOTS.get(day, saved.get("sha256")))
    if stamp.utcoffset() != timedelta(0) or saved != _receipt(day, stats):
        raise ValueError(f"{day} receipt differs from verified file or source identity")
    return stats


def _publish(source: Path, dest: Path, day: date, stats: dict) -> None:
    """Stage beside the final directory. Never modify an existing bundle."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{day}-"))
    try:
        target = stage / source.name
        with source.open("rb") as src, target.open("xb") as out:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
        _check_digest(target, stats["sha256"])
        receipt = _receipt(day, stats)
        receipt["imported_at_utc"] = datetime.now(UTC).isoformat()
        with (stage / "receipt.json").open("x", encoding="utf-8") as f:
            json.dump(receipt, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        _plain(dest)
        if dest.exists():
            raise FileExistsError(f"Archive already present at {dest}")
        stage.rename(dest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def run(archive: Path, start: date, through: date, at: datetime, *,
        pilot_root: Path | None = None, import_pilots: bool = False,
        local_file: Path | None = None, import_sha256: str | None = None) -> dict:
    """Plan by default. Verify both local pilots before publishing either one."""
    sessions = schedule(start, through, at)
    days = {s.day for s in sessions}
    _plain(archive)
    if archive.exists() and not archive.is_dir():
        raise ValueError("Archive root must be a directory")
    if import_pilots and pilot_root is None:
        raise ValueError("Import requires a pilot root")
    if import_sha256 is not None and local_file is None:
        raise ValueError("A reviewed digest requires a local file")
    if local_file is not None and pilot_root is not None:
        raise ValueError("Select either the pilot pair or one local file")
    if pilot_root is not None:
        if not PILOTS.keys() <= days:
            raise ValueError("Requested range must include both pilots for pilot checks")
        a, p = archive.resolve(), pilot_root.resolve()
        if a.is_relative_to(p) or p.is_relative_to(a):
            raise ValueError("Choose separate pilot and archive trees")

    verified = {}
    checked = set()
    for s in sessions:
        folder = _bundle(archive, s.day)
        current = archive
        for part in folder.relative_to(archive).parts:
            current = current / part
            if current not in checked:
                _plain(current)
                if current.exists() and not current.is_dir():
                    raise ValueError(f"Expected an archive directory at {current}")
                checked.add(current)
        if folder.exists():
            verified[s.day] = _verify(folder, s.day)

    inputs = {}
    if pilot_root is not None:
        for day, expected in PILOTS.items():
            source = pilot_root / f"{day:%Y/%m}" / f"{day}.csv.gz"
            inputs[day] = (source, inspect_file(source, day, expected))
    if local_file is not None:
        day = date.fromisoformat(local_file.name.removesuffix(".csv.gz"))
        if day not in days or local_file.name != f"{day}.csv.gz":
            raise ValueError("Expected a YYYY-MM-DD.csv.gz file for a selected trading day")
        if local_file.resolve().is_relative_to(archive.resolve()):
            raise ValueError("Local input must be outside the archive")
        stats = inspect_file(local_file, day, import_sha256)
        if day in PILOTS and stats["sha256"] != PILOTS[day]:
            raise ValueError(f"{day} differs from the reviewed pilot")
        if day in verified and stats != verified[day]:
            raise ValueError(f"{day} differs from the archived source, review separately")
        inputs[day] = (local_file, stats)

    imported = 0
    if import_pilots or import_sha256 is not None:
        for day, (source, stats) in inputs.items():
            if day not in verified:
                folder = _bundle(archive, day)
                _publish(source, folder, day, stats)
                verified[day] = _verify(folder, day)
                imported += 1

    missing = [s.day for s in sessions if s.due and s.day not in verified]
    pending = [s.day for s in sessions if not s.due and s.day not in verified]
    return dict(sessions=len(sessions), first=str(sessions[0].day), last=str(sessions[-1].day),
                early_closes=sum(s.early_close for s in sessions),
                verified=len(verified), archived_bytes=sum(v["bytes"] for v in verified.values()),
                pending=len(pending), pending_dates=list(map(str, pending)),
                missing=len(missing), missing_keys=list(map(object_key, missing)),
                pilot_files=len(inputs) if pilot_root is not None else 0, imported=imported,
                inputs={str(d): info for d, (_, info) in inputs.items()},
                needed_keys=[object_key(day) for day in missing if day not in inputs])
