"""Exact fixed-point candle accumulation and checked numeric publication.

Native reported volume is retained as integer microshares. The existing
indicator SQLite and JSON numeric contract is int/float, with no schema
migration. Publish a fractional share value only when its shortest decimal
float representation retains the original microshare quantity. This is
not a claim of exact binary representation of decimal fractions.
"""
from decimal import Decimal
import math

MICROSHARES_PER_SHARE = 1_000_000
MAX_SQLITE_INTEGER = 2**63 - 1


def valid_reported_shares(value):
    """Candle result only; do not use this for whole-share quote counters."""
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def publish_microshares(value: int) -> int | float | None:
    """Return shares, preserving all six decimal digits or signal unavailable."""
    if type(value) is not int or value < 0:
        return None
    whole, fractional = divmod(value, MICROSHARES_PER_SHARE)
    if whole > MAX_SQLITE_INTEGER:
        return None
    if not fractional:
        return whole
    exact = Decimal(f"{whole}.{fractional:06d}")
    number = float(exact)
    if math.isfinite(number) and Decimal(str(number)) == exact:
        return number
    return None
