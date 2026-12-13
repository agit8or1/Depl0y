"""Naive-UTC time helpers replacing the deprecated datetime.utcnow()/utcfromtimestamp().

Depl0y stores naive UTC datetimes (SQLite/MySQL DateTime columns without a zone) and
serialises them with isoformat() without an offset. These helpers return exactly what
datetime.utcnow() / datetime.utcfromtimestamp() returned — naive datetimes in UTC — so
stored values, comparisons with existing rows, JSON output and migrations are unchanged.
"""
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Current UTC time as a naive datetime (drop-in for datetime.utcnow())."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utcfromtimestamp(ts: float) -> datetime:
    """UTC datetime for a POSIX timestamp, naive (drop-in for datetime.utcfromtimestamp())."""
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)
