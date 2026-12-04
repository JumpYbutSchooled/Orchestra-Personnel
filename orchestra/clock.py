"""One place to get "now", so tests can move time forward.

All timestamps are stored as naive UTC datetimes. That works the same on
SQLite and Postgres (TIMESTAMP WITHOUT TIME ZONE).
"""
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
