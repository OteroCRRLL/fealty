from __future__ import annotations

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import QuotaSettings, Settings
from fealty.google_auth import Credentials, GoogleOAuth, TokenStore
from fealty.quota import QuotaBudgetExceededError, QuotaTracker
from fealty.youtube import QuotaExhaustedError, YouTubeApiError, YouTubeClient
from tests import fakes
from tests.conftest import FakeClock


def _client(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    clock: FakeClock,
    budget: int = 100,
) -> tuple[YouTubeClient, QuotaTracker]:
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=budget), clock)
    return YouTubeClient(http, Credentials(oauth, store), quota), quota


def test_paginate_follows_pages_and_meters_each_call(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok())
    route = fakes.mock_subscriptions(
        router, [[fakes.sub_item("UC1", "A")], [fakes.sub_item("UC2", "B")]]
    )
    yt, quota = _client(google_settings, sessions, http, clock)
    items = list(yt.paginate("subscriptions.list", {"part": "snippet", "mine": "true"}))
    assert [i["snippet"]["title"] for i in items] == ["A", "B"]
    assert route.call_count == 2
    assert route.calls[1].request.url.params["pageToken"] == "p1"
    assert route.calls[0].request.headers["Authorization"] == "Bearer access-1"
    assert quota.used_today() == 2
    assert yt.units_spent == 2


def test_expired_access_token_is_refreshed_once(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok("old"), fakes.token_ok("new"))
    route = router.get(fakes.SUBSCRIPTIONS_URL).mock(
        side_effect=[fakes.api_error(401, "authError"), fakes.subscriptions_page([])]
    )
    yt, quota = _client(google_settings, sessions, http, clock)
    yt.get("subscriptions.list", {"mine": "true"})
    assert route.calls[1].request.headers["Authorization"] == "Bearer new"
    assert quota.used_today() == 2  # failed calls are charged too


def test_google_quota_error_is_specific(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok())
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(403, "quotaExceeded"))
    yt, quota = _client(google_settings, sessions, http, clock)
    with pytest.raises(QuotaExhaustedError):
        yt.get("subscriptions.list", {})
    # The project's quota is used up: no more calls until Google resets it.
    assert quota.paused_until is not None
    assert quota.paused_until >= quota.next_reset()
    with pytest.raises(QuotaBudgetExceededError):
        yt.get("subscriptions.list", {})


def test_rate_limit_is_not_a_daily_pause(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok())
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(403, "rateLimitExceeded"))
    yt, quota = _client(google_settings, sessions, http, clock)
    with pytest.raises(QuotaExhaustedError):
        yt.get("subscriptions.list", {})
    assert quota.paused_until is None  # too many calls per minute: try again later today


def test_other_api_errors_keep_reason(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok())
    router.get(fakes.SUBSCRIPTIONS_URL).mock(
        return_value=fakes.api_error(403, "subscriptionForbidden")
    )
    yt, _ = _client(google_settings, sessions, http, clock)
    with pytest.raises(YouTubeApiError) as exc_info:
        yt.get("subscriptions.list", {})
    assert exc_info.value.reason == "subscriptionForbidden"
    assert not isinstance(exc_info.value, QuotaExhaustedError)


def test_budget_blocks_call_before_any_request(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    token_route = fakes.mock_token(router, fakes.token_ok())
    api_route = router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.subscriptions_page([]))
    yt, quota = _client(google_settings, sessions, http, clock, budget=1)
    quota.record("videos.list", 1)
    with pytest.raises(QuotaBudgetExceededError):
        yt.get("subscriptions.list", {})
    assert api_route.call_count == 0
    assert token_route.call_count == 0


def test_your_api_key_carries_public_data_on_the_shared_project(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    fakes.mock_token(router, fakes.token_ok("access-1"))
    subs = router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.subscriptions_page([]))
    videos = fakes.mock_videos(router, [])
    _, quota = _client(google_settings, sessions, http, clock)
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    yt = YouTubeClient(http, Credentials(oauth, store), quota, "MYKEY", key_for_public_data=True)
    yt.get("subscriptions.list", {"mine": "true"})
    yt.get("videos.list", {"id": "a"})
    # Your subscriptions need the login; public data goes on your key (your quota).
    assert subs.calls.last.request.headers["authorization"] == "Bearer access-1"
    assert "x-goog-api-key" not in subs.calls.last.request.headers
    assert videos.calls.last.request.headers["x-goog-api-key"] == "MYKEY"
    assert "authorization" not in videos.calls.last.request.headers
