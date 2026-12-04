"""Time helpers. All stored datetimes are naive UTC."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    """Current time as naive UTC (what we store in SQLite)."""
    return datetime.now(UTC).replace(tzinfo=None)
