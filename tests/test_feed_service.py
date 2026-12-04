from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from mytube.config import FeedSettings
from mytube.feed_service import FeedNotFoundError, FeedService, InvalidSessionError
from mytube.formatting import format_ago, format_duration, format_views
from mytube.models import Channel, Impression, Subscription, Video
from tests.conftest import FakeClock

SESSION = "tab-aaaaaaaa"


def _seed(
    sessions: sessionmaker[Session],
    channels: int,
    videos: int,
    now: datetime,
    subscribed: bool = True,
) -> None:
    with sessions.begin() as s:
        for c in range(channels):
            cid = f"UC{c}"
            s.add(Channel(id=cid, title=f"Channel {c}"))
            s.add(Subscription(user_id=1, channel_id=cid, active=subscribed))
            for v in range(videos):
                s.add(
                    Video(
                        id=f"{cid}-v{v}",
                        channel_id=cid,
                        title=f"Video {v} of {c}",
                        published_at=now - timedelta(days=30 + v),
                        duration_seconds=600,
                    )
                )


@pytest.fixture
def feed(sessions: sessionmaker[Session], clock: FakeClock) -> FeedService:
    return FeedService(sessions, FeedSettings(size=6), clock, random.Random(1))


def test_feed_returns_cards_and_records_impressions(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    result = feed.refresh(SESSION)
    assert len(result.cards) == 6
    card = result.cards[0]
    assert card.title.startswith("Video")
    assert card.channel_title.startswith("Channel")
    with sessions() as s:
        shown = list(s.scalars(select(Impression.video_id).where(Impression.session_id == SESSION)))
    assert sorted(shown) == sorted(c.video_id for c in result.cards)


def test_refresh_never_repeats_within_a_session(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    seen: list[str] = []
    for _ in range(8):  # 8 refreshes x 6 = 48 of the 50 videos
        seen += [c.video_id for c in feed.refresh(SESSION).cards]
    assert len(seen) == len(set(seen)) == 48


def test_new_session_can_show_the_same_videos_again(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=2, videos=3, now=clock())  # exactly 6 videos
    first = {c.video_id for c in feed.refresh(SESSION).cards}
    second = {c.video_id for c in feed.refresh("tab-bbbbbbbb").cards}
    assert first == second


def test_session_that_saw_everything_starts_over(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=2, videos=4, now=clock())  # 8 videos, feeds of 6
    feed.refresh(SESSION)
    result = feed.refresh(SESSION)  # only 2 unseen left
    assert result.released_session
    assert len(result.cards) == 6


def test_unsubscribed_and_unavailable_and_live_videos_are_excluded(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=1, videos=3, now=clock())
    with sessions.begin() as s:
        s.add(Channel(id="UCgone", title="Unsubscribed"))
        s.add(Subscription(user_id=1, channel_id="UCgone", active=False))
        s.add(Video(id="x-old-sub", channel_id="UCgone", title="t", published_at=clock()))
        s.add(
            Video(id="x-private", channel_id="UC0", title="", published_at=clock(), available=False)
        )
        s.add(
            Video(
                id="x-live", channel_id="UC0", title="t", published_at=clock(), live_content="live"
            )
        )
    ids = {c.video_id for c in feed.refresh(SESSION).cards}
    assert ids == {"UC0-v0", "UC0-v1", "UC0-v2"}


def test_boost_is_stored_and_shown_on_cards(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=1, videos=2, now=clock())
    feed.set_boost("UC0", True)
    assert feed.boosted_channels() == {"UC0"}
    assert all(c.boosted for c in feed.refresh(SESSION).cards)
    feed.set_boost("UC0", False)
    assert feed.boosted_channels() == set()


def test_boost_unknown_channel_fails(feed: FeedService) -> None:
    with pytest.raises(KeyError):
        feed.set_boost("UCnope", True)


@pytest.mark.parametrize(
    "bad", ["", "short", "has spaces in it", "x" * 65, "<script>alert</script>"]
)
def test_invalid_session_ids_are_rejected(feed: FeedService, bad: str) -> None:
    with pytest.raises(InvalidSessionError):
        feed.refresh(bad)


def test_fresh_upload_is_marked_fresh(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=6, videos=2, now=clock())
    with sessions.begin() as s:
        s.add(
            Video(
                id="brand-new",
                channel_id="UC0",
                title="New!",
                published_at=clock() - timedelta(hours=5),
            )
        )
    cards = {c.video_id: c for c in feed.refresh(SESSION).cards}
    assert cards["brand-new"].slot == "fresh"


def test_formatting_helpers() -> None:
    now = datetime(2026, 12, 4)
    assert format_duration(630) == "10:30"
    assert format_duration(3723) == "1:02:03"
    assert format_duration(None) == ""
    assert format_ago(now - timedelta(days=3), now) == "3 days ago"
    assert format_ago(now - timedelta(days=400), now) == "1 year ago"
    assert format_ago(now - timedelta(seconds=10), now) == "just now"
    assert format_views(999) == "999 views"
    assert format_views(1) == "1 view"
    assert format_views(1200) == "1.2K views"
    assert format_views(3_000_000) == "3M views"


def test_daily_uploader_gets_fresh_slot_once_per_session(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=30, videos=3, now=clock())
    with sessions.begin() as s:
        for d in range(7):
            s.add(
                Video(
                    id=f"daily-{d}",
                    channel_id="UC0",
                    title="Daily",
                    published_at=clock() - timedelta(days=d, hours=1),
                )
            )
    feed = FeedService(sessions, FeedSettings(size=10), clock, random.Random(2))
    fresh_per_refresh = [
        sum(c.slot == "fresh" and c.channel_id == "UC0" for c in feed.refresh(SESSION).cards)
        for _ in range(5)
    ]
    assert sum(fresh_per_refresh) == 1


# --- Stable feed, history and replacement -----------------------------------------------------


def test_current_feed_stays_until_refresh(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    first = feed.current(SESSION)  # creates the first feed
    again = feed.current(SESSION)  # e.g. back from the status page
    assert [c.video_id for c in again.cards] == [c.video_id for c in first.cards]
    assert (again.index, again.total) == (1, 1)
    refreshed = feed.refresh(SESSION)
    assert not {c.video_id for c in refreshed.cards} & {c.video_id for c in first.cards}
    assert feed.current(SESSION).feed_id == refreshed.feed_id


def test_opened_video_is_replaced_in_place(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    before = feed.current(SESSION)
    opened = before.cards[2]
    replacement = feed.open_video(SESSION, before.feed_id, opened.video_id)
    assert replacement is not None
    assert replacement.position == opened.position
    after = feed.current(SESSION)
    ids = [c.video_id for c in after.cards]
    assert opened.video_id not in ids
    assert ids[2] == replacement.video_id
    # Everything else unchanged, in the same order.
    assert (
        ids[:2] + ids[3:]
        == [c.video_id for c in before.cards][:2] + [c.video_id for c in before.cards][3:]
    )
    # The replacement is new to this session, and preferably from another channel.
    assert replacement.video_id not in {c.video_id for c in before.cards}
    assert replacement.channel_id not in {
        c.channel_id for c in after.cards if c is not after.cards[2]
    }


def test_opening_twice_replaces_once(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    current = feed.current(SESSION)
    video = current.cards[0].video_id
    assert feed.open_video(SESSION, current.feed_id, video) is not None
    assert feed.open_video(SESSION, current.feed_id, video) is None
    assert len(feed.current(SESSION).cards) == 6


def test_opened_video_is_not_shown_again_in_the_session(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    current = feed.current(SESSION)
    opened = current.cards[0].video_id
    feed.open_video(SESSION, current.feed_id, opened)
    for _ in range(5):
        assert opened not in {c.video_id for c in feed.refresh(SESSION).cards}


def test_history_lets_you_go_back_to_a_previous_feed(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=10, videos=5, now=clock())
    first = feed.current(SESSION)
    feed.refresh(SESSION)
    third = feed.refresh(SESSION)
    assert (third.index, third.total) == (3, 3)
    back = feed.view(SESSION, 1)
    assert [c.video_id for c in back.cards] == [c.video_id for c in first.cards]
    assert (back.index, back.total) == (1, 3)
    with pytest.raises(FeedNotFoundError):
        feed.view(SESSION, 4)


def test_open_video_rejects_bad_feed_id(feed: FeedService) -> None:
    with pytest.raises(FeedNotFoundError):
        feed.open_video(SESSION, "not-a-feed", "v")
    assert feed.open_video(SESSION, "0123456789abcdef", "v") is None
