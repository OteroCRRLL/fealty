"""Parsing of timestamps returned by YouTube."""

from __future__ import annotations

from datetime import UTC, datetime


def parse_api_time(value: str | None) -> datetime | None:
    """Parse an API timestamp like '2020-01-02T03:04:05Z' into naive UTC."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(UTC).replace(tzinfo=None)
