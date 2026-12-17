"""Compare one Massive flat file with the retained December 9 minute archive.

Offline unless --fetch. A fetch streams one fixed HTTPS GET through SHA-256.
No redirects, retries, bucket listing, credential changes or output files.
"""
from __future__ import annotations

import argparse
from datetime import UTC, date, datetime
import getpass
import hashlib
import hmac
import http.client
import os
from pathlib import Path
import sys
import time
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import minute_archive as archive

DAY = date(2026, 12, 9)
HOST = "files.massive.com"
PATH = "/flatfiles/" + archive.object_key(DAY)
ACCESS = "MASSIVE_S3_ACCESS_KEY_ID"
SECRET = "MASSIVE_S3_SECRET_ACCESS_KEY"
LIMIT = 64 * 1024 * 1024
CHUNK = 256 * 1024
TIMEOUT = 30


class Review(Exception):
    """Only operator-safe diagnostics. Never include remote or vault text."""


def vault_path(explicit):
    if explicit is not None:
        return explicit
    if os.environ.get("MB_MASSIVE_ECFG"):
        return Path(os.environ["MB_MASSIVE_ECFG"])
    if os.environ.get("MB_VAULT"):
        return Path(os.environ["MB_VAULT"]) / "secure_massive.ecfg"
    raise Review("Specify the encrypted configuration with --ecfg.")


def unlock(path: Path, *, reader=None):
    if path.suffix.lower() != ".ecfg" or not path.is_file():
        raise Review("Select an existing encrypted .ecfg file outside the checkout.")
    if reader is None:
        try:
            from mb_tools.secure_config import load_ecfg as reader
        except ImportError:
            raise Review("Use closeout-qa with mb_tools.secure_config installed.") from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Encrypted config password: ")
    except getpass.GetPassWarning:
        raise Review("Hidden input unavailable. Use an interactive console.") from None
    if not password:
        raise Review("Empty password. No request sent.")
    try:
        values = reader(path, password)
    except Exception:
        raise Review("Could not unlock the encrypted configuration. Check file and password.") from None

    for name in (ACCESS, SECRET):
        value = values.get(name) if isinstance(values, dict) else None
        if (not isinstance(value, str) or not value or not value.isascii()
                or not value.isprintable() or " " in value):
            raise Review(f"Missing or invalid {name} in the selected encrypted configuration.")
    return values[ACCESS], values[SECRET]


def object_path(day: date) -> str:
    if type(day) is not date:
        raise Review("Expected a minute archive trade date.")
    return "/flatfiles/" + archive.object_key(day)


def sign(access: str, secret: str, now: datetime, *, day: date = DAY) -> dict[str, str]:
    """AWS SigV4 for this exact queryless S3 GET with an empty payload."""
    if now.utcoffset() is None:
        raise Review("UTC-aware signing time required.")
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    scope = f"{stamp[:8]}/us-east-1/s3/aws4_request"
    empty = hashlib.sha256(b"").hexdigest()
    headers = {"host": HOST, "x-amz-content-sha256": empty, "x-amz-date": stamp}
    names = ";".join(headers)
    canonical = "".join(f"{name}:{value}\n" for name, value in headers.items())
    request = f"GET\n{object_path(day)}\n\n{canonical}\n{names}\n{empty}"
    request_hash = hashlib.sha256(request.encode("ascii")).hexdigest()
    to_sign = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{request_hash}"
    key = ("AWS4" + secret).encode("ascii")
    for part in scope.split("/"):
        key = hmac.digest(key, part.encode("ascii"), "sha256")
    signature = hmac.digest(key, to_sign.encode("ascii"), "sha256").hex()
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    )
    return headers


def read_object(response, *, sink=None):
    """Digest the compressed entity exactly as received. No decompression."""
    if response.status != 200:
        raise Review(f"HTTP {int(response.status)}. No retry or redirect followed.")
    size = response.getheader("Content-Length")
    if size is not None:
        if not size.isdecimal() or len(size) > 12 or not 0 < int(size) <= LIMIT:
            raise Review("Invalid or oversized Content-Length.")
        size = int(size)
    digest = hashlib.sha256()
    total = 0
    while True:
        data = response.read(min(CHUNK, LIMIT + 1 - total))
        if not data:
            break
        total += len(data)
        if total > LIMIT:
            raise Review("Object exceeded the 64 MiB transfer limit.")
        if sink is not None and sink.write(data) != len(data):
            raise Review("Incomplete write of the compressed response.")
        digest.update(data)
    if not total or (size is not None and total != size):
        raise Review("Empty or incomplete response.")
    return total, digest.hexdigest()


def fetch_once(access: str, secret: str, *, day: date = DAY, sink=None):
    conn = http.client.HTTPSConnection(HOST, timeout=TIMEOUT)
    try:
        conn.set_debuglevel(0)
        headers = sign(access, secret, datetime.now(UTC), day=day)
        conn.request("GET", object_path(day), headers=headers)
        with conn.getresponse() as response:
            return read_object(response, sink=sink)
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    parser.add_argument("--ecfg", type=Path, help="Encrypted configuration for the S3 key pair")
    parser.add_argument("--fetch", action="store_true", help="Compare one remote object in memory")
    args = parser.parse_args(argv)
    phase = "archive verification"
    try:
        report = archive.run(args.archive_root, DAY, DAY, datetime.now(UTC))
        if report["verified"] != 1:
            raise Review("December 9 is missing. Check the minute archive root.")
        expected = archive.PILOTS[DAY]
        size = report["archived_bytes"]
        print(f"Verified local minute archive | {DAY} | {size:,} bytes")
        print(f"Local SHA-256  {expected}")
        print(f"Object  https://{HOST}{PATH}")
        if not args.fetch:
            print("PLAN_ONLY | No credential access, provider requests or file writes.")
            return 0
        phase = "credential check"
        access, secret = unlock(vault_path(args.ecfg))
        phase = "single HTTPS GET"
        print("Comparing one remote file. No retries.", flush=True)
        started = time.monotonic()
        actual_size, actual = fetch_once(access, secret)
        seconds = time.monotonic() - started
        print(f"HTTP 200 | {actual_size:,} bytes | {seconds:.2f} seconds")
        print(f"Remote SHA-256 {actual}")
        if size != actual_size or expected != actual:
            raise Review("Remote bytes differ from the retained file. Archive unchanged.")
        print("PASS | Compressed size and SHA-256 match. One GET. Archive unchanged.")
        return 0
    except Review as exc:
        print(f"REVIEW | {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Cancelled. Archive unchanged.", file=sys.stderr)
    except Exception:
        # Vault, HTTP and TLS exceptions can contain sensitive text.
        print(f"REVIEW | Failed during {phase}. Archive unchanged.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
