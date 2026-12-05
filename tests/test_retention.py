"""YouTube's time limits: public data refreshed or deleted within 30 days, account data
deleted on disconnect (developer policies III.E.4 and III.D.2)."""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import RssClient
from fealty.config import QuotaSettings, RetentionSettings, Settings, SyncSettings
from fealty.google_auth import Credentials, GoogleOAuth, TokenStore
from fealty.models import Channel, ChannelPref, Subscription, SyncRun, Video, VideoState
from fealty.quota import QuotaTracker
from fealty.retention import (
    FORGOTTEN_DATE,
    forget_account_data,
    purge_expired,
    refresh,
    videos_due,
)
from fealty.sync import KIND_REFRESH, KIND_SUBSCRIPTIONS, SyncService
from fealty.youtube import YouTubeApiError, YouTubeClient
from tests import fakes
from tests.conftest import FakeClock

CHANNELS_URL = f"{fakes.API_BASE}/channels"
RETENTION = RetentionSettings()
SETTINGS = RETENTION


def _channel(s: Session, channel_id: str, now: datetime) -> None:
    """A channel refreshed and with its catalog downloaded at ``now``."""
    s.add(Channel(id=channel_id, title=channel_id, refreshed_at=now, catalog_synced_at=now))


@pytest.fixture
def yt(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> YouTubeClient:
    fakes.mock_token(router, fakes.token_ok(expires_in=10**6))
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=1000), clock)
    return YouTubeClient(http, Credentials(oauth, store), quota)


def _add(
    sessions: sessionmaker[Session],
    refreshed: datetime,
    video_ids: list[str],
    channel_id: str = "UCa",
) -> None:
    with sessions.begin() as s:
        if s.get(Channel, channel_id) is None:
            s.add(
                Channel(
                    id=channel_id,
                    title=f"Channel {channel_id}",
                    refreshed_at=refreshed,
                    catalog_synced_at=refreshed,
                )
            )
        for vid in video_ids:
            s.add(
                Video(
                    id=vid,
                    channel_id=channel_id,
                    title=f"Old title {vid}",
                    description="old",
                    published_at=datetime(2025, 1, 1),
                    view_count=1,
                    refreshed_at=refreshed,
                )
            )


def _video(sessions: sessionmaker[Session], vid: str) -> Video | None:
    with sessions() as s:
        return s.get(Video, vid)


# --- purge (no network) -------------------------------------------------------------------


def test_purge_deletes_videos_not_refreshed_in_30_days(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _add(sessions, clock() - timedelta(days=31), ["old"])
    _add(sessions, clock() - timedelta(days=29), ["recent"])

    result = purge_expired(sessions, RETENTION, clock())

    assert result.videos_deleted == 1
    assert _video(sessions, "old") is None
    # Regression: the channel expired too, but that must not take its fresh videos with it.
    assert _video(sessions, "recent") is not None
    with sessions() as s:
        channel = s.get(Channel, "UCa")
        assert channel is not None
        # Its catalog has a hole now: downloaded again once possible.
        assert channel.catalog_synced_at is None


def test_purge_keeps_only_the_id_of_a_video_in_the_users_history(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _add(sessions, clock() - timedelta(days=31), ["watched"])
    with sessions.begin() as s:
        s.add(VideoState(user_id=1, video_id="watched", watched_at=clock()))

    result = purge_expired(sessions, RETENTION, clock())

    assert result.videos_kept_as_id == 1
    video = _video(sessions, "watched")
    assert video is not None
    assert video.title == ""
    assert video.description == ""
    assert video.view_count is None
    assert video.thumbnail_url is None
    assert video.published_at == FORGOTTEN_DATE
    assert video.available is False
    assert video.refreshed_at is None
    with sessions() as s:
        assert s.get(VideoState, (1, "watched")) is not None


def test_purge_deletes_old_channels_but_keeps_a_starred_one_as_id(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    old = clock() - timedelta(days=31)
    _add(sessions, old, [], channel_id="UCgone")
    _add(sessions, old, [], channel_id="UCstar")
    with sessions.begin() as s:
        s.add(ChannelPref(user_id=1, channel_id="UCstar", boosted=True))

    purge_expired(sessions, RETENTION, clock())

    with sessions() as s:
        assert s.get(Channel, "UCgone") is None
        star = s.get(Channel, "UCstar")
        assert star is not None
        assert star.title == ""


def test_purge_deletes_subscriptions_not_read_again_in_30_days(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _add(sessions, clock(), [])
    with sessions.begin() as s:
        s.add(Subscription(user_id=1, channel_id="UCa", first_seen_at=clock() - timedelta(days=40)))
        s.add(
            SyncRun(
                kind=KIND_SUBSCRIPTIONS,
                trigger="schedule",
                status="ok",
                started_at=clock() - timedelta(days=31),
                finished_at=clock() - timedelta(days=31),
            )
        )

    assert purge_expired(sessions, RETENTION, clock()).subscriptions == 1


def test_purge_keeps_subscriptions_read_recently(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _add(sessions, clock(), [])
    with sessions.begin() as s:
        s.add(Subscription(user_id=1, channel_id="UCa", first_seen_at=clock() - timedelta(days=40)))
        s.add(
            SyncRun(
                kind=KIND_SUBSCRIPTIONS,
                trigger="schedule",
                status="ok",
                started_at=clock() - timedelta(hours=6),
                finished_at=clock() - timedelta(hours=6),
            )
        )

    assert purge_expired(sessions, RETENTION, clock()).subscriptions == 0


def test_forget_account_data(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    _add(sessions, clock(), [])
    with sessions.begin() as s:
        s.add(Subscription(user_id=1, channel_id="UCa"))
    with sessions.begin() as s:
        assert forget_account_data(s) == 1
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Subscription)) == 0


# --- refresh -------------------------------------------------------------------------------


def test_videos_due_spreads_the_catalog_over_the_cycle(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    # 1000 videos, refreshed within 25 days, a run every 6 hours: 100 runs, 10 videos each.
    _add(sessions, clock() - timedelta(days=1), [f"v{i}" for i in range(1000)])
    with sessions() as s:
        assert len(videos_due(s, RETENTION, clock())) == 10


def test_videos_due_takes_every_overdue_video(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    _add(sessions, clock() - timedelta(days=1), [f"new{i}" for i in range(100)])
    _add(sessions, clock() - timedelta(days=26), [f"old{i}" for i in range(30)])
    with sessions() as s:
        due = videos_due(s, RETENTION, clock())
    assert len(due) == 30
    assert all(v.startswith("old") for v in due)


def test_refresh_updates_details_and_forgets_deleted_videos(
    sessions: sessionmaker[Session],
    yt: YouTubeClient,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    _add(sessions, clock() - timedelta(days=26), ["kept", "deleted"])
    videos = fakes.mock_videos(router, [fakes.video_item("kept", title="New title", views=99)])
    router.get(CHANNELS_URL).mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": "UCa", "snippet": {"title": "Renamed"}}]}
        )
    )

    result = refresh(yt, sessions, RETENTION, clock)

    assert (result.videos, result.videos_gone, result.channels) == (1, 1, 1)
    assert videos.call_count == 1  # one call for up to 50 videos: 1 unit
    kept = _video(sessions, "kept")
    assert kept is not None
    assert (kept.title, kept.view_count, kept.refreshed_at) == ("New title", 99, clock())
    assert _video(sessions, "deleted") is None
    with sessions() as s:
        channel = s.get(Channel, "UCa")
        assert channel is not None
        assert (channel.title, channel.refreshed_at) == ("Renamed", clock())


def test_refresh_failure_deletes_nothing(
    sessions: sessionmaker[Session],
    yt: YouTubeClient,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    # Regression guard: an error reply must not be read as "every video was deleted".
    _add(sessions, clock() - timedelta(days=26), ["a", "b"])
    router.get(f"{fakes.API_BASE}/videos").mock(return_value=fakes.api_error(500, "backendError"))

    with pytest.raises(YouTubeApiError):
        refresh(yt, sessions, RETENTION, clock)

    assert _video(sessions, "a") is not None
    assert _video(sessions, "b") is not None


def test_refresh_forgets_a_closed_channel(
    sessions: sessionmaker[Session],
    yt: YouTubeClient,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    _add(sessions, clock() - timedelta(days=26), [], channel_id="UCclosed")
    router.get(CHANNELS_URL).mock(return_value=httpx.Response(200, json={"items": []}))

    result = refresh(yt, sessions, RETENTION, clock)

    assert result.channels_gone == 1
    with sessions() as s:
        assert s.get(Channel, "UCclosed") is None


def test_refresh_job_is_recorded_and_waits_for_its_interval(
    sessions: sessionmaker[Session],
    yt: YouTubeClient,
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    service = SyncService(sessions, yt, RssClient(http), SyncSettings(), clock)
    _add(sessions, clock() - timedelta(days=1), ["a"])
    fakes.mock_videos(router, [fakes.video_item("a")])
    router.get(CHANNELS_URL).mock(return_value=httpx.Response(200, json={"items": []}))

    assert service.refresh_due()
    service.refresh_data("manual")
    assert not service.refresh_due()
    clock.advance(hours=RETENTION.refresh_interval_hours)
    assert service.refresh_due()
    with sessions() as s:
        assert s.scalar(select(func.count()).where(SyncRun.kind == KIND_REFRESH)) == 1


def test_retention_limit_cannot_exceed_30_days() -> None:
    with pytest.raises(ValueError, match="30"):
        RetentionSettings(max_age_days=31)


def test_expired_unavailable_placeholder_does_not_reset_the_catalog(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    # Regression: a bare-id placeholder expiring must not trigger a full catalog download.
    now = clock()
    with sessions.begin() as s:
        _channel(s, "UCa", now)
        s.add(
            Video(
                id="private1",
                channel_id="UCa",
                title="",
                published_at=now,
                available=False,
                refreshed_at=now - timedelta(days=31),
            )
        )
    purge_expired(sessions, SETTINGS, now)
    with sessions() as s:
        channel = s.get(Channel, "UCa")
        assert channel is not None
        assert channel.catalog_synced_at is not None


def test_refresh_rechecks_placeholders_and_brings_back_public_ones(
    sessions: sessionmaker[Session], yt: YouTubeClient, router: respx.Router, clock: FakeClock
) -> None:
    now = clock()
    old = now - timedelta(days=26)
    with sessions.begin() as s:
        _channel(s, "UCa", now)
        for vid in ("still_private", "now_public"):
            s.add(
                Video(
                    id=vid,
                    channel_id="UCa",
                    title="",
                    published_at=old,
                    available=False,
                    refreshed_at=old,
                )
            )
    fakes.mock_videos(router, [fakes.video_item("now_public")])
    refresh(yt, sessions, SETTINGS, clock)
    with sessions() as s:
        private = s.get(Video, "still_private")
        assert private is not None
        assert (private.available, private.refreshed_at) == (False, now)
        public = s.get(Video, "now_public")
        assert public is not None
        assert public.available is True
