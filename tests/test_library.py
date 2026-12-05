from __future__ import annotations

import random
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import FeedSettings, PlayerSettings
from fealty.feed_service import FeedService
from fealty.library import LibraryService, UnknownVideoError
from fealty.models import Channel, Subscription, Video
from tests.conftest import FakeClock


@pytest.fixture
def library(sessions: sessionmaker[Session], clock: FakeClock) -> LibraryService:
    with sessions.begin() as s:
        s.add(Channel(id="UC1", title="One"))
        s.add(Subscription(user_id=1, channel_id="UC1", active=True))
        for i in range(10):
            s.add(
                Video(
                    id=f"v{i}",
                    channel_id="UC1",
                    title=f"Video {i}",
                    published_at=clock() - timedelta(days=i + 30),
                    duration_seconds=1000,
                )
            )
    return LibraryService(sessions, PlayerSettings(), clock)


def test_progress_below_threshold_is_not_watched(library: LibraryService) -> None:
    assert library.save_progress("v1", 300, 1000) is False
    assert library.state("v1").position_seconds == 300
    assert not library.state("v1").watched


def test_progress_past_threshold_marks_watched(library: LibraryService) -> None:
    assert library.save_progress("v1", 700, 1000) is True
    assert library.state("v1").watched
    assert "v1" in library.hidden_ids()
    assert [i.video_id for i in library.watched()] == ["v1"]


def test_progress_fills_missing_duration(
    library: LibraryService, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as s:
        video = s.get(Video, "v2")
        assert video is not None
        video.duration_seconds = None
    library.save_progress("v2", 10, 1234.5)
    with sessions() as s:
        video = s.get(Video, "v2")
        assert video is not None
        assert video.duration_seconds == 1234


def test_continue_watching_lists_started_unfinished_videos(
    library: LibraryService, clock: FakeClock
) -> None:
    library.save_progress("v1", 120, 1000)
    clock.advance(minutes=5)
    library.save_progress("v2", 60, 1000)
    library.save_progress("v3", 5, 1000)  # just a peek
    library.save_progress("v4", 800, 1000)  # watched
    library.save_progress("v5", 100, 1000)
    library.set_vetoed("v5", True)
    items = library.continue_watching()
    assert [i.video_id for i in items] == ["v2", "v1"]  # last played first
    assert items[1].progress == pytest.approx(0.12)


def test_resume_position(library: LibraryService) -> None:
    library.save_progress("v1", 5, 1000)
    assert library.resume_at("v1") == 0
    library.save_progress("v1", 250.9, 1000)
    assert library.resume_at("v1") == 250
    assert library.resume_at("v9") == 0


def test_unwatching_starts_over(library: LibraryService) -> None:
    library.save_progress("v1", 900, 1000)
    library.set_watched("v1", False)
    state = library.state("v1")
    assert not state.watched
    assert state.position_seconds is None
    assert "v1" not in library.hidden_ids()


def test_watch_later_and_hidden(library: LibraryService) -> None:
    library.set_later("v1", True)
    library.set_later("v2", True)
    library.set_watched("v2", True)  # watched videos leave the list
    assert [i.video_id for i in library.watch_later()] == ["v1"]
    assert "v1" not in library.hidden_ids()  # saved, not hidden
    library.set_vetoed("v3", True)
    assert library.hidden_ids() == {"v2", "v3"}
    library.set_vetoed("v3", False)
    assert library.hidden_ids() == {"v2"}


def test_unknown_video_is_rejected(library: LibraryService) -> None:
    with pytest.raises(UnknownVideoError):
        library.set_watched("nope", True)
    with pytest.raises(UnknownVideoError):
        library.save_progress("nope", 1, 2)


def test_player_not_found_error_hides_video(
    library: LibraryService, sessions: sessionmaker[Session]
) -> None:
    library.report_player_error("v1", 150)  # embedding disabled: still exists
    library.report_player_error("v2", 100)  # deleted or private
    with sessions() as s:
        v1, v2 = s.get(Video, "v1"), s.get(Video, "v2")
        assert v1 is not None
        assert v2 is not None
        assert v1.available is True
        assert v2.available is False


def test_feed_never_shows_watched_or_hidden_videos(
    library: LibraryService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    for i in range(8):
        library.set_watched(f"v{i}", True) if i % 2 else library.set_vetoed(f"v{i}", True)
    feed = FeedService(
        sessions, FeedSettings(size=5), clock, random.Random(1), hidden=library.hidden_ids
    )
    for n in range(3):
        ids = {c.video_id for c in feed.refresh(f"tab-session{n}").cards}
        assert ids == {"v8", "v9"}


def test_seen_from_card_is_replaced_by_an_unseen_video(
    library: LibraryService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    feed = FeedService(
        sessions, FeedSettings(size=3), clock, random.Random(1), hidden=library.hidden_ids
    )
    current = feed.current("tab-12345678")
    seen = current.cards[0].video_id
    library.set_watched(seen, True)
    replacement = feed.replace_video("tab-12345678", current.feed_id, seen)
    assert replacement is not None
    assert replacement.video_id != seen
    assert seen not in {c.video_id for c in feed.current("tab-12345678").cards}


# --- Newest: uploads newest first --------------------------------------------------------


def test_newest_is_every_upload_by_date(
    library: LibraryService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    with sessions.begin() as s:
        # Not shown: a guest channel (no subscription), an unsubscribed one, a live stream and
        # a deleted video.
        s.add(Channel(id="UCguest", title="Guest"))
        s.add(Channel(id="UCold", title="Old"))
        s.add(Subscription(user_id=1, channel_id="UCold", active=False))
        for vid, cid, extra in (
            ("guest", "UCguest", {}),
            ("unsub", "UCold", {}),
            ("live", "UC1", {"live_content": "live"}),
            ("gone", "UC1", {"available": False}),
        ):
            s.add(Video(id=vid, channel_id=cid, title=vid, published_at=clock(), **extra))
    items, more = library.newest()
    assert [i.video_id for i in items] == [f"v{i}" for i in range(10)]
    assert not more


def test_newest_marks_seen_and_leaves_out_hidden(library: LibraryService) -> None:
    library.set_watched("v1", True)
    library.set_vetoed("v2", True)
    items, _ = library.newest()
    ids = [i.video_id for i in items]
    assert "v2" not in ids
    assert [i.video_id for i in items if i.watched] == ["v1"]


def test_newest_pages_and_channel(
    library: LibraryService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    first, more = library.newest(page_size=4)
    assert [i.video_id for i in first] == ["v0", "v1", "v2", "v3"]
    assert more
    last, more = library.newest(page=3, page_size=4)
    assert [i.video_id for i in last] == ["v8", "v9"]
    assert not more
    with sessions.begin() as s:
        s.add(Channel(id="UC2", title="Two"))
        s.add(Subscription(user_id=1, channel_id="UC2", active=True))
        s.add(Video(id="w0", channel_id="UC2", title="Two's", published_at=clock()))
    assert [i.video_id for i in library.newest()[0]][:2] == ["w0", "v0"]
    assert [i.video_id for i in library.newest(channel_id="UC2")[0]] == ["w0"]
