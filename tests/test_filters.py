from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from mytube.config import FeedSettings, FilterSettings, GuestSettings
from mytube.feed import SLOT_GUEST, SessionFilters
from mytube.feed_service import FeedService
from mytube.guests import KIND_MENTION, GuestService
from mytube.models import Channel, ChannelLink, Subscription, Video
from tests.conftest import FakeClock

NOW = datetime(2026, 12, 1, 12, 0)
CFG = FilterSettings()  # short < 15 min, long > 40 min


@pytest.mark.parametrize(
    ("duration", "minutes", "allowed"),
    [
        ("any", None, True),
        ("short", 14.9, True),
        ("short", 15, False),
        ("medium", 15, True),
        ("medium", 40, True),
        ("medium", 41, False),
        ("long", 40, False),
        ("long", 40.1, True),
        ("short", None, False),  # unknown length never matches a length filter
    ],
)
def test_duration_filter(duration: str, minutes: float | None, allowed: bool) -> None:
    seconds = None if minutes is None else round(minutes * 60)
    assert SessionFilters(duration).allows(NOW, seconds, NOW, CFG, 7) is allowed


def test_new_only_filter() -> None:
    f = SessionFilters(new_only=True)
    assert f.allows(NOW - timedelta(days=6), 600, NOW, CFG, 7)
    assert not f.allows(NOW - timedelta(days=8), 600, NOW, CFG, 7)


def test_parse_ignores_unknown_values() -> None:
    assert SessionFilters.parse("short", "1") == SessionFilters("short", True)
    assert SessionFilters.parse("huge", "") == SessionFilters()
    assert SessionFilters.parse(None, None) == SessionFilters()
    assert not SessionFilters.parse("any", "0").active


def _seed(sessions: sessionmaker[Session], now: datetime) -> None:
    """Channels A..E, each with: 5 short old, 5 long old, 2 short new, 1 long new videos."""
    with sessions.begin() as s:
        for c in "ABCDE":
            s.add(Channel(id=c, title=c))
            s.add(Subscription(user_id=1, channel_id=c, active=True))
            videos = (
                [("so", 10, 100 + i) for i in range(5)]
                + [("lo", 60, 100 + i) for i in range(5)]
                + [("sn", 10, 1 + i) for i in range(2)]
                + [("ln", 60, 3)]
            )
            for i, (kind, minutes, days) in enumerate(videos):
                s.add(
                    Video(
                        id=f"{c}-{kind}-{i}",
                        channel_id=c,
                        title=kind,
                        published_at=now - timedelta(days=days),
                        duration_seconds=minutes * 60,
                    )
                )


@pytest.fixture
def feed(sessions: sessionmaker[Session], clock: FakeClock) -> FeedService:
    _seed(sessions, clock())
    return FeedService(sessions, FeedSettings(size=10), clock, random.Random(2))


def test_short_filter_only_gives_short_videos(feed: FeedService) -> None:
    cards = feed.refresh("tab-12345678", SessionFilters("short")).cards
    assert len(cards) == 10
    assert all(c.duration_seconds == 600 for c in cards)


def test_new_only_gives_recent_videos_and_stops_instead_of_repeating(
    feed: FeedService, clock: FakeClock
) -> None:
    only_new = SessionFilters(new_only=True)
    first = feed.refresh("tab-12345678", only_new)
    assert all(c.published_at >= clock() - timedelta(days=7) for c in first.cards)
    assert not first.filters_exhausted  # 15 new videos: a full feed of 10
    second = feed.refresh("tab-12345678", only_new)
    # Only 5 new videos left: a short feed, nothing repeated, the session is kept.
    assert len(second.cards) == 5
    assert second.filters_exhausted
    assert not second.released_session
    assert not {c.video_id for c in second.cards} & {c.video_id for c in first.cards}
    third = feed.refresh("tab-12345678", only_new)
    assert third.cards == []
    # Without filters the session goes on normally.
    assert len(feed.refresh("tab-12345678").cards) == 10


def test_combined_filters(feed: FeedService) -> None:
    cards = feed.refresh("tab-12345678", SessionFilters("long", new_only=True)).cards
    assert sorted(c.video_id for c in cards) == [f"{c}-ln-12" for c in "ABCDE"]


def test_replacement_respects_filters(feed: FeedService) -> None:
    short = SessionFilters("short")
    current = feed.refresh("tab-12345678", short)
    for card in current.cards[:5]:
        replacement = feed.open_video("tab-12345678", current.feed_id, card.video_id, short)
        assert replacement is not None
        assert replacement.duration_seconds == 600


def test_guest_videos_respect_filters(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    _seed(sessions, clock())
    with sessions.begin() as s:
        s.add(Channel(id="G", title="Guest"))
        s.add(
            Video(
                id="G-long",
                channel_id="G",
                title="t",
                published_at=clock(),
                duration_seconds=3600,
                view_count=10,
            )
        )
        for src in "AB":
            s.add(ChannelLink(source_channel_id=src, target_channel_id="G", kind=KIND_MENTION))
    guests = GuestService(sessions, GuestSettings(share=0.2, min_position=0), clock)
    feed = FeedService(sessions, FeedSettings(size=10), clock, random.Random(2), guests=guests)
    short = feed.refresh("tab-12345678", SessionFilters("short")).cards
    assert all(c.slot != SLOT_GUEST for c in short)
    assert len(short) == 10  # the guest slots went to regular short videos
    long_cards = feed.refresh("tab-87654321", SessionFilters("long")).cards
    assert [c.video_id for c in long_cards if c.slot == SLOT_GUEST] == ["G-long"]


def test_changing_filters_does_not_use_up_the_videos_on_screen(feed: FeedService) -> None:
    """Regression (owner): after changing a filter, the videos of the previous feed never
    came back in the session. Only Refresh (or opening a video) should use them up."""
    first = feed.refresh("tab-12345678")
    opened = first.cards[0].video_id
    feed.open_video("tab-12345678", first.feed_id, opened)
    on_screen = feed.current("tab-12345678")
    # Filter on, then off again: both changes release the feed being left.
    short = feed.refresh("tab-12345678", SessionFilters("short"), release_feed=on_screen.feed_id)
    back = feed.refresh("tab-12345678", SessionFilters(), release_feed=short.feed_id)
    seen_later: set[str] = {c.video_id for c in back.cards}
    for _ in range(6):
        seen_later |= {c.video_id for c in feed.refresh("tab-12345678").cards}
    released = {c.video_id for c in on_screen.cards} - {opened}
    assert released & seen_later  # they can come back...
    assert opened not in seen_later  # ...but an opened video stays used up
    # A manual Refresh (no release) uses the feed up, as before.
    last = feed.current("tab-12345678")
    following = feed.refresh("tab-12345678")
    assert not {c.video_id for c in following.cards} & {c.video_id for c in last.cards}
