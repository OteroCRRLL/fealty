from __future__ import annotations

from datetime import datetime

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import RssClient
from fealty.config import QuotaSettings, Settings, SyncSettings
from fealty.google_auth import Credentials, GoogleOAuth, TokenStore
from fealty.models import Channel, Subscription, SyncRun
from fealty.quota import QuotaTracker
from fealty.sync import (
    RemoteSubscription,
    SyncService,
    apply_subscriptions,
    parse_api_time,
)
from fealty.youtube import YouTubeApiError, YouTubeClient
from tests import fakes
from tests.conftest import FakeClock


def _remote(channel_id: str, title: str = "T") -> RemoteSubscription:
    return RemoteSubscription(channel_id, title, "", None, datetime(2024, 1, 1))


def _active_ids(s: Session) -> set[str]:
    return set(s.scalars(select(Subscription.channel_id).where(Subscription.active.is_(True))))


@pytest.fixture
def service(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> SyncService:
    fakes.mock_token(router, fakes.token_ok(expires_in=10**6))
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)
    yt = YouTubeClient(http, Credentials(oauth, store), quota)
    return SyncService(
        sessions, yt, RssClient(http), SyncSettings(subscriptions_interval_hours=6), clock
    )


def test_parse_api_time_to_naive_utc() -> None:
    assert parse_api_time("2024-01-02T03:04:05Z") == datetime(2024, 1, 2, 3, 4, 5)
    assert parse_api_time("2024-01-02T05:04:05+02:00") == datetime(2024, 1, 2, 3, 4, 5)
    assert parse_api_time(None) is None


def test_apply_adds_removes_and_resubscribes(sessions: sessionmaker[Session]) -> None:
    now = datetime(2026, 1, 1)
    with sessions.begin() as s:
        assert apply_subscriptions(s, [_remote("A"), _remote("B")], now) == (2, 0)
    with sessions.begin() as s:
        assert apply_subscriptions(s, [_remote("B"), _remote("C")], now) == (1, 1)
    with sessions.begin() as s:
        assert _active_ids(s) == {"B", "C"}
        # Unsubscribed channel is kept, inactive, with its data.
        old = s.get(Subscription, (1, "A"))
        assert old is not None
        assert not old.active
        assert old.unsubscribed_at == now
        assert s.get(Channel, "A") is not None
    with sessions.begin() as s:
        assert apply_subscriptions(s, [_remote("A"), _remote("B"), _remote("C")], now) == (1, 0)
        assert _active_ids(s) == {"A", "B", "C"}


def test_apply_updates_channel_title(sessions: sessionmaker[Session]) -> None:
    now = datetime(2026, 1, 1)
    with sessions.begin() as s:
        apply_subscriptions(s, [_remote("A", "Old name")], now)
    with sessions.begin() as s:
        apply_subscriptions(s, [_remote("A", "New name")], now)
    with sessions() as s:
        channel = s.get(Channel, "A")
        assert channel is not None
        assert channel.title == "New name"


def test_sync_stores_channels_and_records_run(
    service: SyncService, router: respx.Router, sessions: sessionmaker[Session]
) -> None:
    fakes.mock_subscriptions(
        router, [[fakes.sub_item("UC1", "One"), fakes.sub_item("UC2", "Two")], []]
    )
    result = service.sync_subscriptions(trigger="manual")
    assert (result.total, result.added, result.removed, result.units) == (2, 2, 0, 2)
    with sessions() as s:
        assert _active_ids(s) == {"UC1", "UC2"}
        one = s.get(Channel, "UC1")
        assert one is not None
        assert one.thumbnail_url == "https://img.example/UC1.jpg"
    run = service.last_run()
    assert run is not None
    assert (run.status, run.units, run.trigger) == ("ok", 2, "manual")


def test_failure_mid_sync_does_not_unsubscribe(
    service: SyncService, router: respx.Router, sessions: sessionmaker[Session]
) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One"), fakes.sub_item("UC2", "Two")]])
    service.sync_subscriptions(trigger="manual")

    # Second sync: first page OK, second page fails.
    router.get(fakes.SUBSCRIPTIONS_URL).mock(
        side_effect=[
            fakes.subscriptions_page([fakes.sub_item("UC1", "One")], next_token="p1"),
            fakes.api_error(500, "backendError"),
        ]
    )
    with pytest.raises(YouTubeApiError):
        service.sync_subscriptions(trigger="manual")
    with sessions() as s:
        assert _active_ids(s) == {"UC1", "UC2"}
        runs = list(s.scalars(select(SyncRun).order_by(SyncRun.id)))
    assert [r.status for r in runs] == ["ok", "error"]
    assert "backendError" in (runs[-1].summary or "")
    assert runs[-1].units == 2


def test_subscriptions_due_after_interval(
    service: SyncService, router: respx.Router, clock: FakeClock
) -> None:
    assert service.subscriptions_due()
    fakes.mock_subscriptions(router, [[]])
    service.sync_subscriptions(trigger="manual")
    assert not service.subscriptions_due()
    clock.advance(hours=5, minutes=59)
    assert not service.subscriptions_due()
    clock.advance(minutes=1)
    assert service.subscriptions_due()


def test_failed_run_also_waits_for_interval(
    service: SyncService, router: respx.Router, clock: FakeClock
) -> None:
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(500, "backendError"))
    service.run_scheduled()  # must not raise
    run = service.last_run()
    assert run is not None
    assert run.status == "error"
    assert not service.subscriptions_due()  # no retry storm every minute
