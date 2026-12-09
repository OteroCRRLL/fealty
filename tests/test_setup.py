from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import QuotaSettings, Settings
from fealty.quota import QuotaTracker
from fealty.setup import (
    API_LIBRARY_URL,
    CREDENTIALS_URL,
    api_disabled_in,
    api_key_problem,
    check_api_key,
    client_id_problem,
    update_env_file,
)
from fealty.web.app import create_app
from fealty.youtube import API_BASE
from tests import fakes
from tests.conftest import FakeClock

KEY_CHECK_URL = f"{API_BASE}/i18nRegions"
GOOD_CLIENT_ID = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com"
GOOD_API_KEY = "AIza" + "B" * 35
# The app only accepts the Setup page from its own address.
LOCAL = "http://127.0.0.1:8000"
# Another host name counts as a remote device: refused (401 without the PIN, 403 with it).
REFUSED = (401, 403)


def _env(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def _google_error(status: int, reason: str, detail: str | None = None) -> httpx.Response:
    """Shaped like Google's real replies (checked against the live API on 2026-12-05)."""
    error: dict[str, object] = {
        "code": status,
        "message": "error",
        "errors": [{"message": "error", "domain": "global", "reason": reason}],
    }
    if detail:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": detail}]
    return httpx.Response(status, json={"error": error})


# --- .env writing --------------------------------------------------------------------------


def test_update_env_keeps_other_lines_and_replaces_values(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# my notes\nFEALTY_A=1\n\nOTHER=keep\nFEALTY_B=old\n", encoding="utf-8")
    update_env_file(env, {"FEALTY_B": "new", "FEALTY_C": "added"})
    text = env.read_text(encoding="utf-8")
    assert text == "# my notes\nFEALTY_A=1\n\nOTHER=keep\nFEALTY_B=new\nFEALTY_C=added\n"


def test_update_env_creates_the_file_with_a_header(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    update_env_file(env, {"FEALTY_A": "x"})
    text = env.read_text(encoding="utf-8")
    assert text.startswith("# Fealty's secrets")
    assert _env(env) == {"FEALTY_A": "x"}
    assert not list(tmp_path.glob(".env.*"))  # no temporary file left behind


@pytest.mark.parametrize("value", ["", "two words", "a\nFEALTY_EVIL=1", 'quo"te', "x#comment"])
def test_update_env_refuses_values_that_could_break_the_file(tmp_path: Path, value: str) -> None:
    env = tmp_path / ".env"
    env.write_text("FEALTY_A=1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsafe value"):
        update_env_file(env, {"FEALTY_A": value})
    assert env.read_text(encoding="utf-8") == "FEALTY_A=1\n"


def test_value_checks() -> None:
    assert client_id_problem(GOOD_CLIENT_ID) is None
    assert client_id_problem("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ox") is not None
    assert client_id_problem("") is not None
    assert api_key_problem(GOOD_API_KEY) is None
    assert api_key_problem("AIza-too-short") is not None
    assert api_disabled_in("YouTubeApiError: YouTube API 403 accessNotConfigured: off")
    assert not api_disabled_in("YouTubeApiError: YouTube API 403 forbidden: no")
    assert not api_disabled_in(None)


# --- API key check -------------------------------------------------------------------------


@pytest.fixture
def quota(sessions: sessionmaker[Session], clock: FakeClock) -> QuotaTracker:
    return QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)


def test_api_key_check_ok_costs_one_unit_and_sends_the_key_in_a_header(
    http: httpx.Client, router: respx.Router, quota: QuotaTracker
) -> None:
    route = router.get(KEY_CHECK_URL).mock(return_value=httpx.Response(200, json={"items": []}))
    result = check_api_key(http, quota, GOOD_API_KEY)
    assert result.ok
    request = route.calls.last.request
    assert request.headers["X-Goog-Api-Key"] == GOOD_API_KEY
    assert GOOD_API_KEY not in str(request.url)
    assert quota.used_today() == 1


@pytest.mark.parametrize(
    ("reply", "says", "fix_url"),
    [
        (_google_error(400, "badRequest", "API_KEY_INVALID"), "not valid", CREDENTIALS_URL),
        (
            _google_error(403, "accessNotConfigured", "SERVICE_DISABLED"),
            "not enabled",
            API_LIBRARY_URL,
        ),
        (
            _google_error(403, "forbidden", "API_KEY_SERVICE_BLOCKED"),
            "restrictions",
            CREDENTIALS_URL,
        ),
    ],
)
def test_api_key_check_explains_what_is_wrong(
    http: httpx.Client,
    router: respx.Router,
    quota: QuotaTracker,
    reply: httpx.Response,
    says: str,
    fix_url: str,
) -> None:
    router.get(KEY_CHECK_URL).mock(return_value=reply)
    result = check_api_key(http, quota, GOOD_API_KEY)
    assert not result.ok
    assert not result.unknown
    assert says in result.message
    assert result.fix_url == fix_url


def test_api_key_check_without_quota_calls_nothing(
    http: httpx.Client, router: respx.Router, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=1), clock)
    quota.record("subscriptions.list", 1)
    route = router.get(KEY_CHECK_URL)
    result = check_api_key(http, quota, GOOD_API_KEY)
    assert result.unknown
    assert not result.ok
    assert not route.called


# --- Setup page ----------------------------------------------------------------------------


def _token(html: str) -> str:
    found = re.search(r'name="token" value="([^"]+)"', html)
    assert found, "the form has no token"
    return found.group(1)


@pytest.fixture
def first_run(settings: Settings, http: httpx.Client) -> Iterator[tuple[FastAPI, TestClient]]:
    """A fresh install: no Google values, no .env file yet."""
    assert not settings.env_path.exists()
    app = create_app(settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        yield app, client


def test_first_run_opens_the_setup_page(first_run: tuple[FastAPI, TestClient]) -> None:
    _, client = first_run
    resp = client.get("/")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup"
    page = client.get("/setup").text
    assert "http://127.0.0.1:8000/auth/callback" in page  # the redirect URI to copy
    assert 'action="/setup/google"' in page


def test_setup_page_has_every_google_cloud_value_to_paste(
    first_run: tuple[FastAPI, TestClient], settings: Settings
) -> None:
    # Regression: the branding values (home page, privacy policy, domain) were only in the guide,
    # so people following the Setup page didn't know what to fill in.
    _, client = first_run
    page = client.get("/setup").text
    for value in (
        f'id="home-url">{settings.about.home_url}<',
        f'id="privacy-url">{settings.about.privacy_url}<',
        'id="authorized-domain">oterocrrll.github.io<',
    ):
        assert value in page
    for link in ("/projectcreate", "/auth/overview", "/auth/branding", "/auth/clients"):
        assert f"https://console.cloud.google.com{link}" in page
    assert "never needs a card" in page
    assert '<details class="cloud-steps" open>' in page  # open until Google is set up


def test_setup_saves_google_values_and_connects_without_a_restart(
    first_run: tuple[FastAPI, TestClient], settings: Settings
) -> None:
    app, client = first_run
    token = _token(client.get("/setup").text)
    resp = client.post(
        "/setup/google",
        data={"token": token, "client_id": GOOD_CLIENT_ID, "client_secret": "GOCSPX-s3cret_value"},
    )
    assert resp.status_code == 303
    env = _env(settings.env_path)
    assert env["FEALTY_GOOGLE__CLIENT_ID"] == GOOD_CLIENT_ID
    assert env["FEALTY_GOOGLE__CLIENT_SECRET"] == "GOCSPX-s3cret_value"
    Fernet(env["FEALTY_GOOGLE__TOKEN_KEY"].encode())  # a valid key was made
    # Live, no restart: Google is set up and the login goes to Google.
    assert client.get("/health").json()["google"] == "configured"
    assert app.state.google is not None
    login = client.get("/auth/login")
    assert login.headers["location"].startswith("https://accounts.google.com/")
    assert GOOD_CLIENT_ID in login.headers["location"]
    # Until you connect, the feed sends you to Setup; the secret is never shown back.
    assert client.get("/").headers["location"] == "/setup"  # to press "Connect with Google"
    page = client.get("/setup").text
    assert "GOCSPX-s3cret_value" not in page
    assert "Saved. Client ID" in page


def test_setup_rejects_a_bad_client_id_and_writes_nothing(
    first_run: tuple[FastAPI, TestClient], settings: Settings
) -> None:
    _, client = first_run
    token = _token(client.get("/setup").text)
    resp = client.post(
        "/setup/google", data={"token": token, "client_id": "oops", "client_secret": "abc"}
    )
    assert resp.status_code == 400
    assert "doesn&#39;t look like a Client ID" in resp.text
    assert not settings.env_path.exists()


def test_setup_needs_the_token_and_the_local_address(
    first_run: tuple[FastAPI, TestClient], settings: Settings
) -> None:
    app, client = first_run
    data = {"client_id": GOOD_CLIENT_ID, "client_secret": "s"}
    # Another website posting a form: it can't know the token.
    assert client.post("/setup/google", data={**data, "token": "guess"}).status_code == 403
    # A page served under another host name (DNS rebinding): refused even with the token.
    token = _token(client.get("/setup").text)
    with TestClient(app, base_url="http://evil.example:8000") as other:
        assert other.get("/setup").status_code in REFUSED
        assert other.post("/setup/google", data={**data, "token": token}).status_code in REFUSED
    assert not settings.env_path.exists()


def test_setup_does_not_change_google_once_configured(
    google_settings: Settings, http: httpx.Client
) -> None:
    google_settings.env_path.write_text(
        "FEALTY_GOOGLE__CLIENT_ID=test-client-id\n", encoding="utf-8"
    )
    before = google_settings.env_path.read_text(encoding="utf-8")
    app = create_app(google_settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        token = _token(client.get("/setup").text)
        resp = client.post(
            "/setup/google",
            data={"token": token, "client_id": GOOD_CLIENT_ID, "client_secret": "x"},
        )
    assert resp.headers["location"] == "/setup?notice=already_configured"
    assert google_settings.env_path.read_text(encoding="utf-8") == before


def test_api_key_saved_after_a_successful_test_and_used_at_once(
    google_settings: Settings, http: httpx.Client, router: respx.Router
) -> None:
    app = create_app(google_settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        token = _token(client.get("/setup").text)
        router.get(KEY_CHECK_URL).mock(return_value=httpx.Response(200, json={"items": []}))
        page = client.post("/setup/api-key", data={"token": token, "api_key": GOOD_API_KEY})
        assert page.status_code == 200
        assert "The key works." in page.text
        assert GOOD_API_KEY not in page.text
        assert _env(google_settings.env_path)["FEALTY_GOOGLE__API_KEY"] == GOOD_API_KEY
        # The running app uses it straight away for comments.
        threads = router.get(fakes.COMMENT_THREADS_URL).mock(
            return_value=httpx.Response(200, json={"items": []})
        )
        app.state.google.youtube.get("commentThreads.list", {"part": "snippet", "videoId": "v"})
        assert threads.calls.last.request.headers["X-Goog-Api-Key"] == GOOD_API_KEY
        assert client.get("/health").json()["quota_used_today"] == 2  # the test + the call


def test_api_key_not_saved_when_google_refuses_it(
    google_settings: Settings, http: httpx.Client, router: respx.Router
) -> None:
    app = create_app(google_settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        token = _token(client.get("/setup").text)
        router.get(KEY_CHECK_URL).mock(
            return_value=_google_error(400, "badRequest", "API_KEY_INVALID")
        )
        page = client.post("/setup/api-key", data={"token": token, "api_key": GOOD_API_KEY})
    assert page.status_code == 400
    assert "not valid" in page.text
    assert "Not saved." in page.text
    assert "FEALTY_GOOGLE__API_KEY" not in _env(google_settings.env_path)


def test_marking_the_project_published_stops_the_countdown(
    google_settings: Settings, http: httpx.Client
) -> None:
    assert google_settings.google.testing_token_days == 7
    app = create_app(google_settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        token = _token(client.get("/setup").text)
        resp = client.post("/setup/published", data={"token": token})
        assert resp.status_code == 303
        assert "Your project is published" in client.get("/setup").text
    assert _env(google_settings.env_path)["FEALTY_GOOGLE__TESTING_TOKEN_DAYS"] == "0"
    assert google_settings.google.testing_token_days == 0


# --- Fealty's shared Google project -----------------------------------------------------------

SHARED_ID = "999999999999-sharedclient0000000000000000000.apps.googleusercontent.com"
SHARED_SECRET = "GOCSPX-shared-public-by-design"


@pytest.fixture
def shared_run(settings: Settings, http: httpx.Client) -> Iterator[tuple[FastAPI, TestClient]]:
    """A fresh install from a release (shared-client.toml next to config.toml), no .env."""
    assert settings.config_file is not None
    (settings.config_file.parent / "shared-client.toml").write_text(
        f'[google]\nshared_client_id = "{SHARED_ID}"\nshared_client_secret = "{SHARED_SECRET}"\n',
        encoding="utf-8",
    )
    settings.google.shared_client_id = SHARED_ID
    settings.google.shared_client_secret = SHARED_SECRET
    settings.quota.daily_budget = 100
    settings.quota.shared_daily_budget = 40
    app = create_app(settings, http=http, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        yield app, client


def test_shared_project_needs_nothing_set_up(
    shared_run: tuple[FastAPI, TestClient], settings: Settings
) -> None:
    app, client = shared_run
    # The key that encrypts the login was made and saved by itself.
    Fernet(_env(settings.env_path)["FEALTY_GOOGLE__TOKEN_KEY"].encode())
    health = client.get("/health").json()
    assert (health["google"], health["google_project"]) == ("configured", "shared")
    # Smaller share of the project's quota per PC, and fewer stored videos per channel.
    assert health["quota_budget"] == 40
    assert app.state.google.sync._settings.catalog_max_videos == 300
    # First run: the feed sends you to Setup, which is one button.
    assert client.get("/").headers["location"] == "/setup"
    page = client.get("/setup").text
    assert 'href="/auth/login">Connect with Google' in page
    assert "Advanced: use your own Google project" in page
    assert "No weekly login" not in page  # the shared project is published
    login = client.get("/auth/login").headers["location"]
    assert SHARED_ID in login


def test_shared_login_uses_the_shared_client(
    shared_run: tuple[FastAPI, TestClient], router: respx.Router
) -> None:
    _, client = shared_run
    token = fakes.mock_token(router, fakes.token_ok("access-1", refresh_token="refresh-1"))
    login = client.get("/auth/login").headers["location"]
    state = parse_qs(urlparse(login).query)["state"][0]
    fakes.mock_subscriptions(router, [[]])
    client.get(f"/auth/callback?state={state}&code=abc")
    sent = parse_qs(token.calls.last.request.content.decode())
    assert sent["client_id"] == [SHARED_ID]
    assert sent["client_secret"] == [SHARED_SECRET]
    assert client.get("/health").json()["google_connected"] is True


def test_switching_to_your_own_project(
    shared_run: tuple[FastAPI, TestClient], settings: Settings, router: respx.Router
) -> None:
    app, client = shared_run
    app.state.google.store.save("shared-refresh-token", "s")  # connected with the shared project
    revoke = router.post("https://oauth2.googleapis.com/revoke").mock(
        return_value=httpx.Response(200)
    )
    token = _token(client.get("/setup").text)
    resp = client.post(
        "/setup/google",
        data={"token": token, "client_id": GOOD_CLIENT_ID, "client_secret": "GOCSPX-mine"},
    )
    assert resp.status_code == 303
    assert _env(settings.env_path)["FEALTY_GOOGLE__CLIENT_ID"] == GOOD_CLIENT_ID
    health = client.get("/health").json()
    assert health["google_project"] == "own"
    assert health["quota_budget"] == 100  # your own project's budget again
    assert health["google_connected"] is False  # the shared login doesn't work with your client
    assert revoke.call_count == 1  # and it is given back to Google
    assert app.state.google.sync._settings.catalog_max_videos == 0
    assert GOOD_CLIENT_ID in client.get("/auth/login").headers["location"]


def test_your_api_key_gives_the_shared_project_your_own_quota(
    shared_run: tuple[FastAPI, TestClient], settings: Settings, router: respx.Router
) -> None:
    app, client = shared_run
    router.get(KEY_CHECK_URL).mock(return_value=httpx.Response(200, json={"items": []}))
    token = _token(client.get("/setup").text)
    page = client.post("/setup/api-key", data={"token": token, "api_key": GOOD_API_KEY}).text
    assert "Saved." in page
    health = client.get("/health").json()
    assert health["google_project"] == "shared"  # the login doesn't change
    assert health["quota_budget"] == 100  # your key's quota: the full budget again
    assert app.state.google.sync._settings.catalog_max_videos == 0  # whole catalogs


def test_sidebar_says_when_the_shared_quota_is_used_up(
    shared_run: tuple[FastAPI, TestClient],
) -> None:
    app, client = shared_run
    app.state.google.youtube.quota.record("videos.list", 40)  # this PC's share: 40
    page = client.get("/setup").text
    assert "This PC used its share of the quota for today." in page
    assert 'href="/setup#api-key">Use your own API key' in page
    app.state.google.youtube.quota.pause_until_reset()
    assert "The shared quota of all Fealty users is used up today." in client.get("/setup").text


def test_paste_the_address_to_connect_from_another_computer(
    shared_run: tuple[FastAPI, TestClient], router: respx.Router
) -> None:
    """Fealty in Docker on another machine: Google's answer lands on the browser's own
    127.0.0.1, so the user pastes that address on the Setup page instead."""
    _, client = shared_run
    fakes.mock_token(router, fakes.token_ok("access-1", refresh_token="refresh-1"))
    fakes.mock_subscriptions(router, [[]])
    login = client.get("/auth/login").headers["location"]
    state = parse_qs(urlparse(login).query)["state"][0]
    token = _token(client.get("/setup").text)
    wrong = client.post("/auth/paste", data={"token": token, "url": "https://example.com/"})
    assert "notice=paste_not_login" in wrong.headers["location"]
    pasted = f"http://127.0.0.1:8000/auth/callback?state={state}&code=abc&scope=x"
    resp = client.post("/auth/paste", data={"token": token, "url": pasted})
    assert "connected" in resp.headers["location"]
    assert client.get("/health").json()["google_connected"] is True


def test_paste_needs_the_setup_token(shared_run: tuple[FastAPI, TestClient]) -> None:
    _, client = shared_run
    resp = client.post("/auth/paste", data={"token": "nope", "url": "http://x/?state=a&code=b"})
    assert resp.status_code == 403


def test_local_addresses_count_as_this_computer(settings: Settings, http: httpx.Client) -> None:
    settings.server.local_addresses = ["my-nas:8000"]
    app = create_app(settings, http=http, start_scheduler=False)
    with TestClient(app, base_url="http://my-nas:8000") as client:
        assert client.get("/setup").status_code == 200  # no PIN asked
    with TestClient(app, base_url="http://other-host:8000") as client:
        assert client.get("/setup").status_code != 200


def test_with_local_addresses_a_faked_loopback_host_is_not_trusted(
    settings: Settings, http: httpx.Client
) -> None:
    """Regression (review): on a server published to the home network, another device could
    send ``Host: 127.0.0.1:8000`` and skip the PIN. With trusted addresses listed, only they
    count."""
    settings.server.local_addresses = ["my-nas:8000"]
    settings.server.port = 8000
    app = create_app(settings, http=http, start_scheduler=False)
    for faked in ("http://127.0.0.1:8000", "http://localhost:8000"):
        with TestClient(app, base_url=faked) as client:
            assert client.get("/setup").status_code != 200, faked


def test_listening_everywhere_is_not_a_trusted_address(
    settings: Settings, http: httpx.Client
) -> None:
    settings.server.host = "0.0.0.0"
    settings.server.port = 8000
    app = create_app(settings, http=http, start_scheduler=False)
    with TestClient(app, base_url="http://0.0.0.0:8000") as client:
        assert client.get("/setup").status_code != 200
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/setup").status_code == 200  # the default: this computer only


def test_a_trusted_address_through_a_proxy_is_still_remote(
    settings: Settings, http: httpx.Client
) -> None:
    settings.server.local_addresses = ["my-nas:8000"]
    app = create_app(settings, http=http, start_scheduler=False)
    with TestClient(app, base_url="http://my-nas:8000") as client:
        resp = client.get("/setup", headers={"X-Forwarded-For": "203.0.113.9"})
        assert resp.status_code != 200


def test_pasting_a_cancelled_login(
    shared_run: tuple[FastAPI, TestClient],
) -> None:
    _, client = shared_run
    login = client.get("/auth/login").headers["location"]
    state = parse_qs(urlparse(login).query)["state"][0]
    token = _token(client.get("/setup").text)
    pasted = f"http://127.0.0.1:8000/auth/callback?state={state}&error=access_denied"
    resp = client.post("/auth/paste", data={"token": token, "url": pasted})
    assert "login_cancelled" in resp.headers["location"]
    assert client.get("/health").json()["google_connected"] is False
