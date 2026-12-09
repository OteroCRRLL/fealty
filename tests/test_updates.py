"""Update notices and the "Update" button (only published GitHub releases count)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from fealty import __version__, overrides
from fealty.config import Settings
from fealty.updates import (
    KIND_GIT,
    KIND_INSTALLER,
    KIND_OTHER,
    RELEASES_API,
    USER_AGENT,
    Release,
    UpdateChecker,
    UpdateStatus,
    fetch_latest_release,
    install_kind,
    parse_version,
)
from fealty.web.app import create_app
from tests.conftest import FakeClock

LOCAL = "http://127.0.0.1:8000"
# Another host name counts as a remote device: refused (401 without the PIN, 403 with it).
REFUSED = (401, 403)
REPO = "OteroCRRLL/fealty"
LATEST_URL = RELEASES_API.format(repo=REPO)
NEW_TAG = "v99.0.0"


def _release(tag: str = NEW_TAG) -> httpx.Response:
    return httpx.Response(
        200,
        json={"tag_name": tag, "html_url": f"https://github.com/{REPO}/releases/tag/{tag}"},
    )


def _token(html: str) -> str:
    found = re.search(r'name="token" value="([^"]+)"', html)
    assert found, "the form has no token"
    return found.group(1)


# --- versions -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        ("v1.2.3", (1, 2, 3)),
        ("0.10.0", (0, 10, 0)),
        ("v1.2", None),
        ("v1.2.3-beta", None),
        ("0.0.0+unknown", None),
    ],
)
def test_parse_version(text: str, parsed: tuple[int, int, int] | None) -> None:
    assert parse_version(text) == parsed


@pytest.mark.parametrize(
    ("current", "latest", "available"),
    [
        ("0.1.0", "v0.2.0", True),
        ("0.2.0", "v0.2.0", False),
        ("0.10.0", "v0.9.0", False),  # numbers, not text: 10 > 9
        ("0.0.0+unknown", "v0.2.0", False),  # a source tree without a version: never nag
    ],
)
def test_update_available(current: str, latest: str, available: bool) -> None:
    status = UpdateStatus(current, Release(latest, "https://example"), None)
    assert status.available is available


# --- GitHub check -------------------------------------------------------------------------


def test_fetch_latest_release_sends_no_personal_data(
    http: httpx.Client, router: respx.Router
) -> None:
    route = router.get(LATEST_URL).mock(return_value=_release())
    assert fetch_latest_release(http, REPO) == Release(
        NEW_TAG, f"https://github.com/{REPO}/releases/tag/{NEW_TAG}"
    )
    request = route.calls.last.request
    assert request.headers["user-agent"] == USER_AGENT
    assert not request.url.query
    assert "authorization" not in request.headers


def test_no_release_yet_means_no_update(http: httpx.Client, router: respx.Router) -> None:
    router.get(LATEST_URL).mock(return_value=httpx.Response(404, json={}))
    assert fetch_latest_release(http, REPO) is None


def test_failed_check_is_reported_not_raised(
    http: httpx.Client, router: respx.Router, clock: FakeClock
) -> None:
    router.get(LATEST_URL).mock(side_effect=httpx.ConnectError("offline"))
    checker = UpdateChecker(http, REPO, "0.1.0", timedelta(hours=24), clock)
    status = checker.check()
    assert status.error
    assert not status.available
    assert status.checked_at == clock()


def test_check_is_due_once_per_interval(
    http: httpx.Client, router: respx.Router, clock: FakeClock
) -> None:
    router.get(LATEST_URL).mock(return_value=_release())
    checker = UpdateChecker(http, REPO, "0.1.0", timedelta(hours=24), clock)
    assert checker.due()
    checker.check()
    assert not checker.due()
    clock.advance(hours=24)
    assert checker.due()


def test_install_kind_in_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEALTY_IN_DOCKER", "1")
    (tmp_path / ".git").mkdir()
    assert install_kind(tmp_path) == "docker"


def test_install_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEALTY_IN_DOCKER", raising=False)
    assert install_kind(tmp_path) == KIND_OTHER
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "install.ps1").write_text("#", encoding="utf-8")
    assert install_kind(tmp_path) == (KIND_INSTALLER if os.name == "nt" else KIND_OTHER)
    # A developer's Git clone is never overwritten by the installer.
    (tmp_path / ".git").mkdir()
    assert install_kind(tmp_path) == KIND_GIT


# --- the app ------------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.launched: list[tuple[Path, str]] = []
        self.exits = 0

    def launch(self, root: Path, tag: str) -> None:
        self.launched.append((root, tag))

    def exit(self) -> None:
        self.exits += 1


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def installed_root(tmp_path: Path) -> Path:
    root = tmp_path / "Fealty"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "install.ps1").write_text("#", encoding="utf-8")
    return root


def _client(
    settings: Settings, http: httpx.Client, clock: FakeClock, root: Path, recorder: Recorder
) -> Iterator[TestClient]:
    app = create_app(
        settings,
        http=http,
        clock=clock,
        start_scheduler=False,
        app_root=root,
        launch_update=recorder.launch,
        exit_app=recorder.exit,
    )
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        yield client


@pytest.fixture
def client(
    settings: Settings,
    http: httpx.Client,
    clock: FakeClock,
    installed_root: Path,
    recorder: Recorder,
) -> Iterator[TestClient]:
    yield from _client(settings, http, clock, installed_root, recorder)


def _check(client: TestClient) -> None:
    token = _token(client.get("/status").text)
    resp = client.post("/updates/check", data={"token": token})
    assert resp.status_code == 303


def test_sidebar_announces_a_new_release(client: TestClient, router: respx.Router) -> None:
    router.get(LATEST_URL).mock(return_value=_release())
    assert "Update available" not in client.get("/status").text
    _check(client)
    page = client.get("/status").text
    assert f"Update available: {NEW_TAG}" in page
    assert f"Update to {NEW_TAG}" in page


def test_no_notice_when_up_to_date(client: TestClient, router: respx.Router) -> None:
    router.get(LATEST_URL).mock(return_value=_release(f"v{__version__}"))
    _check(client)
    page = client.get("/status").text
    assert "Update available" not in page
    assert "You have the latest release" in page


@pytest.mark.skipif(os.name != "nt", reason="the Update button is for Windows installs")
def test_update_button_runs_the_installer_and_closes_the_app(
    client: TestClient, router: respx.Router, installed_root: Path, recorder: Recorder
) -> None:
    router.get(LATEST_URL).mock(return_value=_release())
    _check(client)
    token = _token(client.get("/status").text)

    resp = client.post("/updates/install", data={"token": token})

    assert resp.status_code == 200
    assert f"Updating to {NEW_TAG}" in resp.text
    assert recorder.launched == [(installed_root, NEW_TAG)]
    assert recorder.exits == 1


def test_update_button_needs_the_token_and_local_address(
    client: TestClient, router: respx.Router, recorder: Recorder
) -> None:
    # Another website must not be able to make Fealty close and reinstall itself.
    router.get(LATEST_URL).mock(return_value=_release())
    _check(client)
    assert client.post("/updates/install", data={"token": "wrong"}).status_code == 403
    assert client.post("/updates/check", data={"token": "wrong"}).status_code == 403
    token = _token(client.get("/status").text)
    evil = TestClient(client.app, base_url="http://evil.example:8000")
    assert evil.post("/updates/install", data={"token": token}).status_code in REFUSED
    assert recorder.launched == []
    assert recorder.exits == 0


def test_nothing_to_install_without_a_newer_release(
    client: TestClient, router: respx.Router, recorder: Recorder
) -> None:
    router.get(LATEST_URL).mock(return_value=httpx.Response(404, json={}))
    _check(client)
    token = _token(client.get("/status").text)
    resp = client.post("/updates/install", data={"token": token})
    assert resp.headers["location"].startswith("/status?notice=update_none")
    assert recorder.launched == []


def test_git_copy_is_never_updated_by_the_button(
    settings: Settings,
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
    installed_root: Path,
    recorder: Recorder,
) -> None:
    (installed_root / ".git").mkdir()
    router.get(LATEST_URL).mock(return_value=_release())
    for client in _client(settings, http, clock, installed_root, recorder):
        _check(client)
        page = client.get("/status").text
        assert "git pull" in page
        assert "Update to" not in page
        resp = client.post("/updates/install", data={"token": _token(page)})
        assert resp.headers["location"].startswith("/status?notice=update_unsupported")
    assert recorder.launched == []


def test_turning_checks_off_hides_the_notice(
    client: TestClient, router: respx.Router, settings: Settings
) -> None:
    router.get(LATEST_URL).mock(return_value=_release())
    _check(client)
    assert "Update available" in client.get("/status").text
    # The Settings form without the checkbox ticked.
    changes = overrides.parse_form({})
    assert changes["updates"] == {"check": False}
    form = {f"{f.section}.{f.key}": str(v) for f, v in overrides.form_values(settings)}
    del form["updates.check"]
    client.post("/settings", data=form)
    assert settings.updates.check is False
    assert "Update available" not in client.get("/status").text
