from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from mytube import db
from mytube.config import GoogleSettings, Settings
from mytube.google_auth import REVOKE_URL
from mytube.logging_setup import setup_logging
from mytube.web.app import create_app
from tests import fakes
from tests.conftest import FakeClock

HEAD_REVISION = db.head_revision()


# --- Without Google configured -------------------------------------------------------------


def test_health_reports_db_ok_and_head_revision(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        body = client.get("/health").json()
    assert body["db_ok"] is True
    assert body["db_revision"] == HEAD_REVISION
    assert body["google"] == "missing"
    assert settings.database.path.is_file()


def test_index_explains_missing_google_setup(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "Google is not configured yet" in resp.text
    assert "http://127.0.0.1:8000/auth/callback" in resp.text


def test_startup_is_idempotent(settings: Settings) -> None:
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            assert client.get("/health").json()["db_ok"] is True
    assert db.current_revision(db.make_engine(settings.database.path)) == HEAD_REVISION


def test_invalid_token_key_is_reported(settings: Settings) -> None:
    settings.google = GoogleSettings(
        client_id="id",
        client_secret=SecretStr("secret"),
        token_key=SecretStr("not-a-fernet-key"),
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").json()["google"] == "bad_key"
        assert "not a valid key" in client.get("/").text


def test_unknown_notice_is_ignored(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        resp = client.get("/?notice=<script>alert(1)</script>")
    assert "<script>alert(1)" not in resp.text


@pytest.mark.usefixtures("_restore_root_logger")
def test_requests_are_logged_without_query_string(settings: Settings) -> None:
    setup_logging(settings.logging)
    with TestClient(create_app(settings)) as client:
        client.get("/health?code=secret-oauth-code")
    for handler in logging.getLogger().handlers:
        handler.flush()
    text = settings.logging.file_path.read_text(encoding="utf-8")
    entries = [json.loads(line) for line in text.splitlines()]
    # The test client itself ("httpx2") logs full URLs; only the app's own lines matter.
    app_lines = [json.dumps(e) for e in entries if e["logger"] != "httpx2"]
    assert not any("secret-oauth-code" in line for line in app_lines)
    req = [e for e in entries if e["msg"] == "request" and e["path"] == "/health"]
    assert req
    assert req[0]["status"] == 200
    assert isinstance(req[0]["duration_ms"], float)
    assert any(e["msg"] == "app started" for e in entries)


# --- With Google configured ----------------------------------------------------------------


@pytest.fixture
def client(
    google_settings: Settings, http: httpx.Client, router: respx.Router, clock: FakeClock
) -> Iterator[TestClient]:
    # After login the app also downloads catalogs: by default every playlist is empty.
    router.get(fakes.PLAYLIST_ITEMS_URL).mock(return_value=httpx.Response(200, json={"items": []}))
    app = create_app(google_settings, http=http, clock=clock, start_scheduler=False)
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _login(client: TestClient, router: respx.Router) -> httpx.Response:
    fakes.mock_token(router, fakes.token_ok("access-1", refresh_token="refresh-1"))
    google_url = client.get("/auth/login").headers["location"]
    state = parse_qs(urlparse(google_url).query)["state"][0]
    return client.get(f"/auth/callback?state={state}&code=the-code")


def test_not_connected_shows_connect_button(client: TestClient) -> None:
    assert "Connect with Google" in client.get("/").text


def test_login_redirects_to_google(client: TestClient) -> None:
    resp = client.get("/auth/login")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://accounts.google.com/")


def test_login_flow_connects_and_syncs_channels(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(
        router, [[fakes.sub_item("UC1", "Zeta channel"), fakes.sub_item("UC2", "alpha channel")]]
    )
    resp = _login(client, router)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/?notice=connected"
    page = client.get("/").text
    assert "Connected since" in page
    assert "Your channels (2)" in page
    # Sorted case-insensitively.
    assert page.index("alpha channel") < page.index("Zeta channel")
    # 1 subscriptions page + 2 (empty) playlist pages per channel (first pass + full pass).
    assert "5 / 100 units used" in page
    assert "2 channels, 0 videos" in page  # catalog run summary
    assert client.get("/health").json()["google_connected"] is True


def test_manual_sync_picks_up_new_subscription(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One")]])
    _login(client, router)
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One"), fakes.sub_item("UC2", "Two")]])
    resp = client.post("/sync/subscriptions")
    assert resp.headers["location"] == "/?notice=synced"
    page = client.get("/").text
    assert "Your channels (2)" in page
    assert "2 channels (+1 / -0)" in page


def test_login_cancelled_by_user(client: TestClient) -> None:
    resp = client.get("/auth/callback?error=access_denied&state=x")
    assert resp.headers["location"] == "/?notice=login_cancelled"


def test_login_with_forged_state_fails(client: TestClient) -> None:
    resp = client.get("/auth/callback?state=forged&code=c")
    assert resp.headers["location"] == "/?notice=login_failed"
    assert "Not connected" in client.get("/").text


def test_sync_when_not_connected(client: TestClient) -> None:
    assert client.post("/sync/subscriptions").headers["location"] == "/?notice=not_connected"


def test_quota_error_is_reported(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(403, "quotaExceeded"))
    assert client.post("/sync/subscriptions").headers["location"] == "/?notice=quota"


def test_expired_connection_asks_to_reconnect(
    client: TestClient, router: respx.Router, clock: FakeClock
) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    clock.advance(days=7)
    # Force a refresh: the API rejects the cached access token, and Google rejects the refresh.
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(401, "authError"))
    fakes.mock_token(router, fakes.token_invalid_grant())
    assert client.post("/sync/subscriptions").headers["location"] == "/?notice=not_connected"
    page = client.get("/").text
    assert "stopped working" in page
    assert "Connect with Google" in page


def test_disconnect_revokes_and_forgets(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    revoke = router.post(REVOKE_URL).mock(return_value=httpx.Response(200))
    assert client.post("/auth/disconnect").headers["location"] == "/?notice=disconnected"
    assert revoke.call_count == 1
    assert "Not connected" in client.get("/").text
