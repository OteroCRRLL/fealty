"""Importing the YouTube watch history from Google Takeout."""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import PlayerSettings, Settings
from fealty.history_import import HistoryFileError, WatchedEntry, parse_history
from fealty.library import SOURCE_IMPORT, LibraryService
from fealty.models import Channel, Subscription, Video, VideoState
from fealty.web.app import create_app
from tests.conftest import LOCAL, FakeClock

LIMIT = 10 * 1024 * 1024  # bytes once unzipped

# Ids are 11 characters, like YouTube's.
A, B, C, OTHER = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "zzzzzzzzzzz"


def _json_history() -> bytes:
    """Google's My Activity format, as Takeout exports it."""
    entries = [
        {
            "header": "YouTube",
            "title": "Watched A",
            "titleUrl": f"https://www.youtube.com/watch?v={A}",
            "subtitles": [{"name": "One", "url": "https://www.youtube.com/channel/UC1"}],
            "time": "2026-11-30T20:15:00.123Z",
            "products": ["YouTube"],
            "activityControls": ["YouTube watch history"],
        },
        # Watched twice: the newest date wins.
        {
            "title": "Watched A",
            "titleUrl": f"https://www.youtube.com/watch?v={A}",
            "time": "2025-01-01T10:00:00Z",
        },
        {
            "title": "Watched B",
            "titleUrl": f"https://www.youtube.com/watch?v={B}",
            "time": "2026-10-01T08:00:00Z",
        },
        # A deleted video: no link.
        {"title": "Watched a video that has been removed", "time": "2026-09-01T08:00:00Z"},
        {
            "title": "Watched elsewhere",
            "titleUrl": f"https://www.youtube.com/watch?v={OTHER}",
            "time": "2026-09-01T08:00:00Z",
        },
    ]
    return json.dumps(entries).encode()


def _html_history() -> bytes:
    return (
        '<div class="content-cell">Has visto <a href="https://www.youtube.com/watch?v='
        f'{A}&amp;t=1">A</a><br><a href="https://www.youtube.com/channel/UC1">One</a><br>'
        "30 nov 2026, 21:15:00 CET</div>"
        f'<div class="content-cell">Has visto <a href="https://www.youtube.com/watch?v={C}">C</a></div>'
    ).encode()


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# --- reading the file -----------------------------------------------------------------------


def test_json_history() -> None:
    entries = {
        e.video_id: e.watched_at
        for e in parse_history("watch-history.json", _json_history(), LIMIT)
    }
    assert entries == {
        A: datetime(2026, 11, 30, 20, 15, 0, 123000),
        B: datetime(2026, 10, 1, 8, 0, 0),
        OTHER: datetime(2026, 9, 1, 8, 0, 0),
    }


def test_html_history_has_ids_without_dates() -> None:
    entries = parse_history("watch-history.html", _html_history(), LIMIT)
    assert {e.video_id for e in entries} == {A, C}
    assert all(e.watched_at is None for e in entries)


def test_takeout_zip_with_translated_names() -> None:
    # Spanish account: folder and file names are translated; the search history is next to it.
    search = json.dumps(
        [{"title": "Searched for x", "titleUrl": "https://www.youtube.com/results?search_query=x"}]
    )
    folder = "Takeout/YouTube y YouTube Music/historial"
    data = _zip(
        {
            f"{folder}/historial de búsquedas.json": search.encode(),
            f"{folder}/historial de reproducciones.json": _json_history(),
            "Takeout/archivo_browser.html": b"<html>Takeout</html>",
        }
    )
    assert {e.video_id for e in parse_history("takeout-2026.zip", data, LIMIT)} == {A, B, OTHER}


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("notes.txt", b"hello"),
        ("watch-history.json", b"{not json"),
        ("watch-history.json", b'{"a": 1}'),
        ("watch-history.html", b"<html>nothing watched</html>"),
        ("takeout.zip", b"PK\x03\x04broken"),
        ("takeout.zip", _zip({"Takeout/readme.txt": b"no history"})),
    ],
)
def test_files_that_are_not_a_history(name: str, data: bytes) -> None:
    with pytest.raises(HistoryFileError):
        parse_history(name, data, LIMIT)


# --- marking videos -------------------------------------------------------------------------


@pytest.fixture
def library(sessions: sessionmaker[Session], clock: FakeClock) -> LibraryService:
    with sessions.begin() as s:
        s.add(Channel(id="UC1", title="One"))
        s.add(Subscription(user_id=1, channel_id="UC1", active=True))
        for vid in (A, B, C):
            s.add(
                Video(
                    id=vid, channel_id="UC1", title=vid, published_at=clock() - timedelta(days=60)
                )
            )
    return LibraryService(sessions, PlayerSettings(), clock)


def test_import_marks_known_videos_and_keeps_your_own_marks(
    library: LibraryService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    library.set_watched(B, True)  # marked by hand before the import
    entries = [
        WatchedEntry(A, datetime(2026, 11, 30, 20, 15)),
        WatchedEntry(B, datetime(2026, 1, 1)),
        WatchedEntry(C, None),  # from an HTML history: no date
        WatchedEntry(OTHER, None),  # not a video of your channels
    ]
    result = library.import_watched(entries)
    assert (result.in_file, result.known, result.marked) == (4, 3, 2)
    with sessions() as s:
        a, b, c = (s.get(VideoState, (1, v)) for v in (A, B, C))
    assert a.watched_at == datetime(2026, 11, 30, 20, 15)
    assert a.watched_source == SOURCE_IMPORT
    assert b.watched_source == "manual"  # untouched
    assert c.watched_at == clock()
    assert A not in {i.video_id for i in library.newest()[0] if not i.watched}
    # Importing the same file again changes nothing.
    assert library.import_watched(entries).marked == 0


def test_undo_import_leaves_your_own_marks(library: LibraryService) -> None:
    library.set_watched(B, True)
    library.import_watched([WatchedEntry(A, None), WatchedEntry(C, None)])
    assert library.imported_count() == 2
    assert library.undo_import() == 2
    assert library.imported_count() == 0
    assert library.state(B).watched
    assert not library.state(A).watched


def test_big_import_in_chunks(library: LibraryService) -> None:
    entries = [WatchedEntry(f"x{i:010d}", None) for i in range(1200)] + [WatchedEntry(A, None)]
    result = library.import_watched(entries)
    assert (result.in_file, result.known, result.marked) == (1201, 1, 1)


# --- the page -------------------------------------------------------------------------------


@pytest.fixture
def pc(settings: Settings, library: LibraryService, clock: FakeClock) -> Iterator[TestClient]:
    with TestClient(
        create_app(settings, clock=clock), base_url=LOCAL, follow_redirects=False
    ) as client:
        yield client


def _token(html: str) -> str:
    found = re.search(r'action="/library/import".*?name="token" value="([^"]+)"', html, re.S)
    assert found
    return found.group(1)


def _upload(client: TestClient, name: str, data: bytes, token: str) -> str:
    resp = client.post("/library/import", data={"token": token}, files={"file": (name, data)})
    assert resp.status_code == 303
    return client.get(resp.headers["location"]).text


def test_import_from_the_library_page(pc: TestClient) -> None:
    token = _token(pc.get("/library").text)
    page = _upload(
        pc, "takeout.zip", _zip({"Takeout/a/watch-history.json": _json_history()}), token
    )
    assert "History imported." in page
    assert "3 videos in your history, 2 from your channels, 2 newly marked watched." in page
    assert "Undo import (2 videos)" in page
    resp = pc.post("/library/import/undo", data={"token": token})
    assert "2 videos unmarked." in pc.get(resp.headers["location"]).text


def test_import_refuses_bad_and_huge_files(pc: TestClient, settings: Settings) -> None:
    token = _token(pc.get("/library").text)
    assert "No watched videos were found" in _upload(pc, "x.html", b"<html></html>", token)
    settings.history_import.max_file_mb = 1
    page = _upload(pc, "x.json", b"[" + b" " * (1024 * 1024 + 10) + b"]", token)
    assert "too big" in page


def test_import_needs_the_pc(pc: TestClient) -> None:
    files = {"file": ("h.json", _json_history())}
    assert pc.post("/library/import", data={"token": "guess"}, files=files).status_code == 403
    phone = TestClient(
        pc.app, base_url="https://my-pc.tail1234.ts.net", headers={"x-forwarded-for": "100.1.2.3"}
    )
    assert phone.post(
        "/library/import", data={"token": _token(pc.get("/library").text)}, files=files
    ).status_code in (401, 403)
