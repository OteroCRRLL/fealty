from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from mytube.config import FeedSettings
from mytube.feed_service import FeedService, InvalidSessionError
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
    result = feed.generate(SESSION)
    assert len(result.cards) == 6
    assert result.candidates == 50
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
        seen += [c.video_id for c in feed.generate(SESSION).cards]
    assert len(seen) == len(set(seen)) == 48


def test_new_session_can_show_the_same_videos_again(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=2, videos=3, now=clock())  # exactly 6 videos
    first = {c.video_id for c in feed.generate(SESSION).cards}
    second = {c.video_id for c in feed.generate("tab-bbbbbbbb").cards}
    assert first == second


def test_session_that_saw_everything_starts_over(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=2, videos=4, now=clock())  # 8 videos, feeds of 6
    feed.generate(SESSION)
    result = feed.generate(SESSION)  # only 2 unseen left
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
    ids = {c.video_id for c in feed.generate(SESSION).cards}
    assert ids == {"UC0-v0", "UC0-v1", "UC0-v2"}


def test_boost_is_stored_and_shown_on_cards(
    feed: FeedService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _seed(sessions, channels=1, videos=2, now=clock())
    feed.set_boost("UC0", True)
    assert feed.boosted_channels() == {"UC0"}
    assert all(c.boosted for c in feed.generate(SESSION).cards)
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
        feed.generate(bad)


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
    cards = {c.video_id: c for c in feed.generate(SESSION).cards}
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
        sum(c.slot == "fresh" and c.channel_id == "UC0" for c in feed.generate(SESSION).cards)
        for _ in range(5)
    ]
    assert sum(fresh_per_refresh) == 1
