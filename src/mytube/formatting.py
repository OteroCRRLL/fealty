"""Small display helpers used by the templates."""

from __future__ import annotations

from datetime import datetime

_AGO_UNITS = (
    (365 * 86400, "year"),
    (30 * 86400, "month"),
    (7 * 86400, "week"),
    (86400, "day"),
    (3600, "hour"),
    (60, "minute"),
)


def format_duration(seconds: int | None) -> str:
    """630 -> '10:30', 3723 -> '1:02:03'."""
    if seconds is None:
        return ""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_ago(value: datetime | None, now: datetime) -> str:
    """'3 days ago', '1 year ago', 'just now'."""
    if value is None:
        return ""
    seconds = int((now - value).total_seconds())
    for size, name in _AGO_UNITS:
        if seconds >= size:
            count = seconds // size
            return f"{count} {name}{'s' if count != 1 else ''} ago"
    return "just now"


def format_views(count: int | None) -> str:
    """1234 -> '1.2K views', 3400000 -> '3.4M views'."""
    if count is None:
        return ""
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if count >= size:
            value = f"{count / size:.1f}".rstrip("0").rstrip(".")
            return f"{value}{suffix} views"
    return f"{count} view{'s' if count != 1 else ''}"


def format_count(count: int | None) -> str:
    """1234 -> '1.2K', 3400000 -> '3.4M'; '' when unknown."""
    if count is None:
        return ""
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if count >= size:
            return f"{count / size:.1f}".rstrip("0").rstrip(".") + suffix
    return str(count)


def format_names(names: list[str] | tuple[str, ...], shown: int = 2) -> str:
    """ "A", "A and B", "A, B and 3 more"."""
    names = list(names)
    if len(names) <= shown:
        return " and ".join(names)
    return f"{', '.join(names[:shown])} and {len(names) - shown} more"
