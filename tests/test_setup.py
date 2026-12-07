from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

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
    # The feed is reachable now, and the secret is never shown back.
    assert client.get("/").status_code == 200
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
