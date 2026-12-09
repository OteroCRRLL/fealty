"""Regression tests for the v0.4.0 security and robustness review (before the public launch)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import QuotaSettings, RemoteSettings, Settings, SyncSettings
from fealty.google_auth import REVOKE_URL, Credentials, GoogleOAuth, TokenStore
from fealty.history_import import HistoryFileError, parse_history
from fealty.quota import QuotaTracker
from fealty.remote import Lockout
from fealty.setup import (
    api_key_problem,
    client_id_problem,
    client_secret_problem,
    update_env_file,
)
from fealty.sync import RemoteSubscription, RssClient, SyncService, apply_subscriptions
from fealty.updates import Release, fetch_latest_release
from fealty.web.app import create_app
from fealty.youtube import YouTubeClient
from tests import fakes
from tests.conftest import LOCAL, FakeClock

CROSS_SITE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}


@pytest.fixture
def client(
    google_settings: Settings, http: httpx.Client, router: respx.Router, clock: FakeClock
) -> Iterator[TestClient]:
    router.get(fakes.PLAYLIST_ITEMS_URL).mock(return_value=httpx.Response(200, json={"items": []}))
    router.get(fakes.RSS_FEED_URL).mock(return_value=fakes.rss_feed([]))
    app = create_app(google_settings, http=http, clock=clock, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as c:
        yield c


# --- Other websites can't give orders to Fealty (CSRF) ----------------------------------------


def test_another_website_cant_disconnect_google(client: TestClient, router: respx.Router) -> None:
    """Regression: a hidden form on any website could POST to 127.0.0.1:8000/auth/disconnect."""
    revoke = router.post(REVOKE_URL).mock(return_value=httpx.Response(200))
    assert client.post("/auth/disconnect", headers=CROSS_SITE).status_code == 403
    assert (
        client.post("/auth/disconnect", headers={"Origin": "https://evil.example"}).status_code
        == 403
    )
    assert client.post("/settings/reset", headers={"Origin": "null"}).status_code == 403
    assert revoke.call_count == 0


def test_fealty_own_pages_can_still_post(client: TestClient, router: respx.Router) -> None:
    router.post(REVOKE_URL).mock(return_value=httpx.Response(200))
    same = {"Sec-Fetch-Site": "same-origin", "Origin": LOCAL}
    assert client.post("/auth/disconnect", headers=same).status_code == 303
    assert client.post("/auth/disconnect").status_code == 303  # old browsers send neither


def test_another_website_cant_spend_quota_with_images(client: TestClient) -> None:
    hidden_image = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
    assert client.get("/watch/abcdefghijk/stats", headers=hidden_image).status_code == 403


def test_links_from_other_websites_still_open(client: TestClient) -> None:
    """Google sends the browser back to /auth/callback: a cross-site top-level navigation."""
    resp = client.get("/auth/callback?state=x&code=y", headers=CROSS_SITE)
    assert resp.status_code != 403


def test_pages_cant_be_framed_by_other_websites(client: TestClient) -> None:
    resp = client.get("/status")
    assert resp.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_library_doesnt_show_text_from_the_address(client: TestClient) -> None:
    """Regression: /library?imported=<any text> showed that text as Fealty's own message."""
    page = client.get("/library?notice=import_done&imported=Your+account+is+hacked").text
    assert "Your account is hacked" not in page


# --- PIN -----------------------------------------------------------------------------------


def test_parallel_wrong_pins_count_before_checking(clock: FakeClock) -> None:
    """Regression: N parallel requests all passed the lockout check before any failure was
    recorded, giving many more guesses than max_attempts."""
    lockout = Lockout(RemoteSettings(max_attempts=3, lockout_minutes=15), clock)
    started = [lockout.begin_attempt() for _ in range(5)]  # all in flight at once
    assert started == [True, True, True, False, False]
    lockout.succeeded()
    assert lockout.begin_attempt()


# --- Untrusted input ----------------------------------------------------------------------------


def _zip(name: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, content)
    return buf.getvalue()


def test_a_zip_bomb_is_refused() -> None:
    """Regression: a small zip that unpacks to GBs was read whole into memory."""
    bomb = _zip("Takeout/watch-history.json", b"[" + b" " * (3 * 1024 * 1024) + b"]")
    with pytest.raises(HistoryFileError, match="too big"):
        parse_history("takeout.zip", bomb, max_unzipped_bytes=1024 * 1024)


def test_deeply_nested_json_is_a_friendly_error() -> None:
    nested = ("[" * 100_000 + "]" * 100_000).encode()
    with pytest.raises(HistoryFileError):
        parse_history("watch-history.json", nested, max_unzipped_bytes=10**9)


def test_env_values_cant_end_with_a_newline(tmp_path: Path) -> None:
    """Regression: ``$`` in the checks also matched before a final newline."""
    assert client_secret_problem("abc\n") is not None
    assert client_secret_problem("abc") is None
    assert client_id_problem("1-a.apps.googleusercontent.com\n") is not None
    assert api_key_problem("AIza" + "a" * 35 + "\n") is not None
    with pytest.raises(ValueError, match="unsafe"):
        update_env_file(tmp_path / ".env", {"FEALTY_X": "abc\n"})


def test_update_link_must_point_to_github(router: respx.Router, http: httpx.Client) -> None:
    router.get("https://api.github.com/repos/o/r/releases/latest").mock(
        return_value=httpx.Response(
            200, json={"tag_name": "v9.9.9", "html_url": "javascript:alert(1)"}
        )
    )
    assert fetch_latest_release(http, "o/r") == Release("v9.9.9", "https://github.com/o/r/releases")


# --- Many subscriptions on the shared quota -------------------------------------------------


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
    yt = YouTubeClient(
        http, Credentials(oauth, store), QuotaTracker(sessions, QuotaSettings(), clock)
    )
    return SyncService(sessions, yt, RssClient(http), SyncSettings(), clock)


def _subscribe(sessions: sessionmaker[Session], *channel_ids: str) -> None:
    remote = [RemoteSubscription(c, f"Channel {c}", "", None, None) for c in channel_ids]
    with sessions.begin() as s:
        apply_subscriptions(s, remote, datetime(2026, 1, 1))


def test_one_broken_channel_doesnt_stop_the_others(
    service: SyncService, sessions: sessionmaker[Session], router: respx.Router
) -> None:
    """Regression: an API error on one channel aborted the whole catalog download, every day,
    for every channel after it."""
    _subscribe(sessions, "UCa", "UCb")
    fakes.mock_rss(router, "UULFa", httpx.Response(404))
    router.get(fakes.PLAYLIST_ITEMS_URL, params__contains={"playlistId": "UULFa"}).mock(
        return_value=fakes.api_error(400, "invalidParameter")
    )
    fakes.mock_playlist(router, "UULFb", ["b1"])
    fakes.mock_videos(router, [fakes.video_item("b1")])
    result = service.sync_catalogs("manual")
    assert result.videos_new == 1  # UCb's video, although UCa failed first


def test_data_is_refreshed_while_catalogs_are_still_downloading(
    service: SyncService, sessions: sessionmaker[Session]
) -> None:
    """Regression: with ~1,000 channels catalogs take weeks; refreshing waited for them, so
    videos passed YouTube's 30 days, were deleted and downloaded again, in a loop."""
    _subscribe(sessions, "UCa")
    assert service.pending_catalog_count() == 1
    assert service.refresh_due()
