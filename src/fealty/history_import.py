"""Read a YouTube watch history exported with Google Takeout.

Google Takeout (takeout.google.com → "YouTube and YouTube Music" → history) gives the history as
an HTML page (the default) or as JSON. The user can upload the downloaded ``.zip`` itself or the
file inside it; folder and file names are translated into the account's language, so inside a zip
the history is found by its content, not by its name.

- JSON (Google's My Activity format): a list of entries; a watched video has
  ``titleUrl = https://www.youtube.com/watch?v=<id>`` and ``time`` (ISO 8601, UTC). Entries of
  deleted videos have no ``titleUrl`` and are skipped.
- HTML: the same links, without reliable dates (they are written in the account's language and
  time zone), so only the video ids are read.

Only video ids and dates are kept, in memory: the file itself is never stored.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime

# https://www.youtube.com/watch?v=<11 characters>, also in HTML (&amp;) and music.youtube.com.
WATCH_RE = re.compile(r"youtube\.com/watch\?v=([A-Za-z0-9_-]{11})")
HISTORY_SUFFIXES = (".json", ".html")


class HistoryFileError(ValueError):
    """The file isn't a YouTube watch history Fealty can read."""


@dataclass(frozen=True)
class WatchedEntry:
    video_id: str
    watched_at: datetime | None


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)  # the database keeps naive UTC
    return parsed


def _from_json(text: str) -> list[WatchedEntry]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:  # RecursionError: absurdly nested JSON
        raise HistoryFileError("This JSON file can't be read.") from exc
    if not isinstance(data, list):
        raise HistoryFileError("This JSON file isn't a YouTube watch history.")
    entries = []
    for item in data:
        if not isinstance(item, dict):
            continue
        match = WATCH_RE.search(str(item.get("titleUrl", "")))
        if match:
            entries.append(WatchedEntry(match.group(1), _parse_time(item.get("time"))))
    return entries


def _from_html(text: str) -> list[WatchedEntry]:
    return [WatchedEntry(video_id, None) for video_id in WATCH_RE.findall(text)]


def _parse_text(name: str, text: str) -> list[WatchedEntry]:
    if name.lower().endswith(".json") or text.lstrip().startswith("["):
        return _from_json(text)
    return _from_html(text)


def _from_zip(data: bytes, max_unzipped_bytes: int) -> list[WatchedEntry]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HistoryFileError("This .zip file is damaged.") from exc
    best: list[WatchedEntry] = []
    with archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.lower().endswith(HISTORY_SUFFIXES):
                continue
            # Read at most the limit (the size in the zip's header could lie).
            with archive.open(info) as member:
                raw = member.read(max_unzipped_bytes + 1)
            if len(raw) > max_unzipped_bytes:
                raise HistoryFileError("This file is too big once unzipped.")
            text = raw.decode("utf-8", errors="replace")
            try:
                entries = _parse_text(info.filename, text)
            except HistoryFileError:
                continue
            # The watch history is the file with the most watched videos (the search history
            # and other files have few or none).
            if len(entries) > len(best):
                best = entries
    return best


def parse_history(filename: str, data: bytes, max_unzipped_bytes: int) -> list[WatchedEntry]:
    """The watched videos in a Takeout zip, JSON or HTML file (newest date per video)."""
    if data[:4] == b"PK\x03\x04":
        entries = _from_zip(data, max_unzipped_bytes)
    elif filename.lower().endswith(HISTORY_SUFFIXES):
        entries = _parse_text(filename, data.decode("utf-8", errors="replace"))
    else:
        raise HistoryFileError("Upload the .zip from Google Takeout, or the .json/.html inside it.")
    if not entries:
        raise HistoryFileError("No watched videos were found in this file.")
    # One entry per video, keeping the most recent date.
    latest: dict[str, datetime | None] = {}
    for entry in entries:
        known = latest.get(entry.video_id)
        if entry.video_id not in latest or (
            entry.watched_at and (known is None or entry.watched_at > known)
        ):
            latest[entry.video_id] = entry.watched_at
    return [WatchedEntry(video_id, at) for video_id, at in latest.items()]
