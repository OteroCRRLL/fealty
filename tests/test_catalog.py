from __future__ import annotations

from datetime import datetime

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import (
    RssClient,
    channel_stats,
    fetch_video_details,
    list_playlist_video_ids,
    long_form_playlist_id,
    parse_duration,
    parse_video,
)
from fealty.config import QuotaSettings, Settings, SyncSettings
from fealty.google_auth import Credentials, GoogleOAuth, TokenStore
from fealty.models import Channel, SyncRun, Video
from fealty.quota import QuotaBudgetExceededError, QuotaTracker
from fealty.sync import KIND_CATALOG, KIND_RSS, SyncService, apply_subscriptions
from fealty.youtube import YouTubeClient
from tests import fakes
from tests.conftest import FakeClock

# --- Pure helpers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("PT10M30S", 630),
        ("PT1H", 3600),
        ("PT1H2M3S", 3723),
        ("P1DT2H", 93600),
        ("PT45S", 45),
        ("P0D", 0),
        (None, None),
        ("garbage", None),
    ],
)
def test_parse_duration(value: str | None, seconds: int | None) -> None:
    assert parse_duration(value) == seconds


def test_long_form_playlist_id() -> None:
    assert long_form_playlist_id("UCabc123") == "UULFabc123"
    with pytest.raises(ValueError, match="channel id"):
        long_form_playlist_id("PLxyz")


def test_parse_video_fields() -> None:
    v = parse_video(fakes.video_item("v1", views=None, embeddable=False, live_details=True))
    assert v is not None
    assert v.duration_seconds == 630
    assert v.view_count is None
    assert v.embeddable is False
    assert v.had_live_details is True
    assert v.live_content == "none"
    assert v.published_at == datetime(2026, 11, 1, 10, 0)
    assert v.thumbnail_url == "https://i.ytimg.com/vi/v1/mqdefault.jpg"


# --- Wiring ---------------------------------------------------------------------------------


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
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)
    return YouTubeClient(http, Credentials(oauth, store), quota)


@pytest.fixture
def service(
    sessions: sessionmaker[Session], yt: YouTubeClient, http: httpx.Client, clock: FakeClock
) -> SyncService:
    return SyncService(sessions, yt, RssClient(http), SyncSettings(), clock)


def _subscribe(sessions: sessionmaker[Session], *channel_ids: str) -> None:
    from fealty.sync import RemoteSubscription

    remote = [RemoteSubscription(c, f"Channel {c}", "", None, None) for c in channel_ids]
    with sessions.begin() as s:
        apply_subscriptions(s, remote, datetime(2026, 1, 1))


def _videos(sessions: sessionmaker[Session], channel_id: str) -> dict[str, Video]:
    with sessions() as s:
        return {v.id: v for v in s.scalars(select(Video).where(Video.channel_id == channel_id))}


# --- API listing ----------------------------------------------------------------------------


def test_list_playlist_paginates(yt: YouTubeClient, router: respx.Router) -> None:
    ids = [f"v{i}" for i in range(120)]
    route = fakes.mock_playlist(router, "UULFa", ids)
    assert list_playlist_video_ids(yt, "UULFa") == ids
    assert route.call_count == 3
    assert yt.units_spent == 3


def test_list_playlist_stops_at_known_video(yt: YouTubeClient, router: respx.Router) -> None:
    route = fakes.mock_playlist(router, "UULFa", [f"v{i}" for i in range(120)])
    assert list_playlist_video_ids(yt, "UULFa", stop_at={"v2", "v80"}) == ["v0", "v1"]
    assert route.call_count == 1


def test_missing_playlist_is_empty(yt: YouTubeClient, router: respx.Router) -> None:
    fakes.mock_missing_playlist(router, "UULFa")
    assert list_playlist_video_ids(yt, "UULFa") == []


def test_video_details_are_batched_by_50(yt: YouTubeClient, router: respx.Router) -> None:
    items = [fakes.video_item(f"v{i}") for i in range(120)]
    route = fakes.mock_videos(router, items)
    details = fetch_video_details(yt, [f"v{i}" for i in range(120)] + ["v0"])  # duplicate
    assert len(details) == 120
    assert route.call_count == 3


def test_rss_client_reads_ids_and_treats_404_as_empty(
    http: httpx.Client, router: respx.Router
) -> None:
    fakes.mock_rss(router, "UULFa", ["x1", "x2"])
    fakes.mock_rss(router, "UULFb", httpx.Response(404))
    rss = RssClient(http)
    assert rss.playlist_video_ids("UULFa") == ["x1", "x2"]
    assert rss.playlist_video_ids("UULFb") == []


# --- Catalog download -----------------------------------------------------------------------


def test_catalog_download_stores_videos_and_costs_one_unit_per_50(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    _subscribe(sessions, "UCa", "UCb")
    fakes.mock_playlist(router, "UULFa", [f"a{i}" for i in range(60)] + ["gone"])
    fakes.mock_missing_playlist(router, "UULFb")
    fakes.mock_videos(router, [fakes.video_item(f"a{i}") for i in range(60)])

    result = service.sync_catalogs("manual")

    assert (result.channels, result.videos_new, result.unavailable) == (2, 60, 1)
    # Pass 1 (RSS, free): UCa's latest 15 in 1 batch; UCb has no feed.
    # Pass 2 (rest): UCa 2 pages + 1 batch (the 46 not yet known), UCb 1 failed call.
    assert result.units == 5
    a = _videos(sessions, "UCa")
    assert sum(v.available for v in a.values()) == 60
    assert a["gone"].available is False
    with sessions() as s:
        for cid in ("UCa", "UCb"):
            channel = s.get(Channel, cid)
            assert channel is not None
            assert channel.catalog_synced_at is not None
    assert service.pending_catalog_count() == 0


def test_catalog_download_skips_done_channels(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    _subscribe(sessions, "UCa")
    route = fakes.mock_playlist(router, "UULFa", ["a1"])
    fakes.mock_videos(router, [fakes.video_item("a1")])
    service.sync_catalogs("manual")
    assert route.call_count == 1  # full pass (the first pass reads the free RSS feed)
    second = service.sync_catalogs("manual")
    assert second.channels == 0
    assert route.call_count == 1


def test_reserve_stop_keeps_newest_videos_of_every_channel(
    service: SyncService,
    sessions: sessionmaker[Session],
    router: respx.Router,
    yt: YouTubeClient,
    clock: FakeClock,
) -> None:
    a_ids = [f"a{i}" for i in range(120)]  # newest first, like the real playlist
    b_ids = [f"b{i}" for i in range(120)]
    _subscribe(sessions, "UCa", "UCb")
    fakes.mock_playlist(router, "UULFa", a_ids)
    fakes.mock_playlist(router, "UULFb", b_ids)
    fakes.mock_videos(router, [fakes.video_item(i) for i in a_ids + b_ids])
    # Budget 100, reserve 20%: whole catalogs only while less than 80 units are used.
    # 75 used; pass 1 (both feeds, 30 ids) = 1 unit; UCa's catalog = 3 pages + 3 batches → 82.
    yt.quota.record("other", 75)

    result = service.sync_catalogs("schedule")

    assert result.paused
    assert set(_videos(sessions, "UCa")) == set(a_ids)
    assert set(_videos(sessions, "UCb")) == set(b_ids[:15])  # in the feed already
    assert service.pending_catalog_count() == 1
    run = service.last_run(KIND_CATALOG)
    assert run is not None
    assert run.status == "ok"
    assert "paused" in (run.summary or "")
    assert not service.catalogs_due()  # waits for the next quota day

    clock.advance(days=1)
    assert service.catalogs_due()
    result = service.sync_catalogs("schedule")
    assert not result.paused
    assert set(_videos(sessions, "UCb")) == set(b_ids)
    assert service.pending_catalog_count() == 0


def test_budget_stop_mid_catalog_keeps_what_was_fetched(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, yt: YouTubeClient
) -> None:
    ids = [f"a{i}" for i in range(600)]
    _subscribe(sessions, "UCa")
    fakes.mock_playlist(router, "UULFa", ids)
    fakes.mock_videos(router, [fakes.video_item(i) for i in ids])
    # 78 used: room for the catalog to start (< 80), then the hard budget (100) stops it.
    # Pass 1: 1 unit (79). Pass 2: 12 pages (91), then 9 batches of 50 reach 100.
    yt.quota.record("other", 78)
    with pytest.raises(QuotaBudgetExceededError):
        service.sync_catalogs("schedule")
    assert len(_videos(sessions, "UCa")) == 15 + 9 * 50  # saved batch by batch
    assert service.pending_catalog_count() == 1


def test_first_pass_reads_rss_and_mixes_channels_in_one_batch(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    channels = {c: [f"{c}-{i}" for i in range(15)] for c in ("UCa", "UCb", "UCc")}
    _subscribe(sessions, *channels)
    for c, ids in channels.items():
        fakes.mock_playlist(router, "UULF" + c[2:], ids)
    videos = fakes.mock_videos(
        router, [fakes.video_item(i) for ids in channels.values() for i in ids]
    )

    result = service.sync_catalogs("manual")

    assert result.videos_new == 45
    # Pass 1: 45 ids from three free feeds = one videos.list call (it was 2 calls per channel).
    # Pass 2: one playlist page per channel, nothing new to fetch.
    assert videos.call_count == 1
    assert result.units == 4
    for c, ids in channels.items():
        assert set(_videos(sessions, c)) == set(ids)


def test_first_pass_falls_back_to_the_playlist_when_rss_fails(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    _subscribe(sessions, "UCa")
    playlist = fakes.mock_playlist(router, "UULFa", ["a1", "a2"])
    fakes.mock_rss(router, "UULFa", httpx.Response(500))
    fakes.mock_videos(router, [fakes.video_item(i) for i in ["a1", "a2"]])
    assert service.sync_catalogs("manual").videos_new == 2
    assert playlist.call_count == 2  # newest page for pass 1, then the full pass


def test_catalog_cap_keeps_the_newest_videos(
    sessions: sessionmaker[Session],
    yt: YouTubeClient,
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    service = SyncService(sessions, yt, RssClient(http), SyncSettings(catalog_max_videos=60), clock)
    ids = [f"a{i}" for i in range(120)]
    _subscribe(sessions, "UCa")
    playlist = fakes.mock_playlist(router, "UULFa", ids)
    fakes.mock_videos(router, [fakes.video_item(i) for i in ids])

    service.sync_catalogs("manual")

    assert set(_videos(sessions, "UCa")) == set(ids[:60])
    assert playlist.call_count == 2  # 2 pages of 50, not 3
    assert service.pending_catalog_count() == 0


def test_unsubscribed_channels_are_not_downloaded(
    service: SyncService, sessions: sessionmaker[Session]
) -> None:
    _subscribe(sessions, "UCa")
    _subscribe(sessions)  # unsubscribe from everything
    assert service.sync_catalogs("manual").channels == 0


# --- New uploads via RSS --------------------------------------------------------------------


def _downloaded(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, ids: list[str]
) -> respx.Route:
    _subscribe(sessions, "UCa")
    playlist = fakes.mock_playlist(router, "UULFa", ids)
    fakes.mock_videos(router, [fakes.video_item(i) for i in [*ids, "new1", "new2"]])
    service.sync_catalogs("manual")
    return playlist


def test_rss_finds_new_upload_for_one_unit(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, yt: YouTubeClient
) -> None:
    _downloaded(service, sessions, router, ["old1", "old2"])
    fakes.mock_rss(router, "UULFa", ["new1", "old1", "old2"])
    before = yt.units_spent
    result = service.check_new_uploads("manual")
    assert (result.channels, result.videos_new, result.catch_ups) == (1, 1, 0)
    assert yt.units_spent - before == 1  # one videos.list call; RSS is free
    assert "new1" in _videos(sessions, "UCa")


def test_rss_without_news_costs_nothing(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, yt: YouTubeClient
) -> None:
    _downloaded(service, sessions, router, ["old1", "old2"])
    fakes.mock_rss(router, "UULFa", ["old1", "old2"])
    before = yt.units_spent
    assert service.check_new_uploads("manual").videos_new == 0
    assert yt.units_spent == before


def test_rss_gap_triggers_api_catch_up(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    playlist = _downloaded(service, sessions, router, ["old1"])
    many_new = [f"n{i}" for i in range(15)]
    fakes.mock_rss(router, "UULFa", many_new)
    # The playlist now has 17 new videos on top of the old one: more than RSS shows.
    newest = [f"n{i}" for i in range(17)]
    playlist.mock(side_effect=None)
    fakes.mock_playlist(router, "UULFa", [*newest, "old1"])
    fakes.mock_videos(router, [fakes.video_item(i) for i in [*newest, "old1"]])

    result = service.check_new_uploads("manual")

    assert result.catch_ups == 1
    assert result.videos_new == 17
    assert set(_videos(sessions, "UCa")) == {"old1", *newest}


def test_unavailable_ids_are_not_paid_for_twice(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, yt: YouTubeClient
) -> None:
    _downloaded(service, sessions, router, ["old1"])
    fakes.mock_rss(router, "UULFa", ["private1", "old1"])  # not returned by videos.list
    service.check_new_uploads("manual")
    before = yt.units_spent
    service.check_new_uploads("manual")
    assert yt.units_spent == before


def test_rss_failure_of_one_channel_does_not_stop_others(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    _subscribe(sessions, "UCa", "UCb")
    fakes.mock_playlist(router, "UULFa", ["a1"])
    fakes.mock_playlist(router, "UULFb", ["b1"])
    fakes.mock_videos(router, [fakes.video_item(i) for i in ["a1", "b1", "b2"]])
    service.sync_catalogs("manual")
    fakes.mock_rss(router, "UULFa", httpx.Response(500))
    fakes.mock_rss(router, "UULFb", ["b2", "b1"])

    result = service.check_new_uploads("manual")

    assert (result.failures, result.channels, result.videos_new) == (1, 1, 1)
    run = service.last_run(KIND_RSS)
    assert run is not None
    assert run.status == "ok"


# --- Scheduling and stats -------------------------------------------------------------------


def test_scheduled_run_does_subscriptions_catalogs_rss_then_refresh(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UCa", "A")]])
    fakes.mock_playlist(router, "UULFa", ["a1"])
    fakes.mock_videos(router, [fakes.video_item("a1")])
    fakes.mock_rss(router, "UULFa", ["a1"])

    service.run_scheduled()

    with sessions() as s:
        kinds = [r.kind for r in s.scalars(select(SyncRun).order_by(SyncRun.id))]
    assert kinds == ["subscriptions", "catalog", "rss", "refresh"]
    assert set(_videos(sessions, "UCa")) == {"a1"}


def test_rss_is_due_again_after_interval(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, clock: FakeClock
) -> None:
    _downloaded(service, sessions, router, ["old1"])
    fakes.mock_rss(router, "UULFa", ["old1"])
    service.check_new_uploads("manual")
    assert not service.rss_due()
    clock.advance(minutes=60)
    assert service.rss_due()


def test_channel_stats_count_only_feed_eligible_videos(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router, clock: FakeClock
) -> None:
    _subscribe(sessions, "UCa")
    ids = ["recent1", "recent2", "old", "live", "upcoming", "gone"]
    fakes.mock_playlist(router, "UULFa", ids)
    fakes.mock_videos(
        router,
        [
            fakes.video_item("recent1", published="2026-11-01T00:00:00Z"),
            fakes.video_item("recent2", published="2026-06-01T00:00:00Z"),
            fakes.video_item("old", published="2020-01-01T00:00:00Z"),
            fakes.video_item("live", live="live"),
            fakes.video_item("upcoming", live="upcoming"),
        ],
    )
    service.sync_catalogs("manual")
    with sessions() as s:
        [stats] = channel_stats(s, 1, clock())
    assert stats.videos == 3
    assert stats.latest_video_at == datetime(2026, 11, 1)
    assert stats.uploads_per_month == round(2 / 12, 1)
