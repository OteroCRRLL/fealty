"""Fealty on the phone: requests through Tailscale need the PIN; the PC never does."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from fealty.config import RemoteSettings, Settings
from fealty.remote import (
    COOKIE_NAME,
    Lockout,
    device_label,
    hash_pin,
    is_local,
    pin_problem,
    verify_pin,
)
from fealty.setup import update_env_file
from fealty.web.app import create_app
from tests.conftest import LOCAL, FakeClock

# How a request from the phone arrives through `tailscale serve` (ipn/ipnlocal/serve.go): the
# phone's Host is kept and X-Forwarded-* headers are always set.
PHONE = "https://my-pc.tail1234.ts.net"
PHONE_HEADERS = {
    "x-forwarded-for": "100.101.102.103",
    "x-forwarded-host": "my-pc.tail1234.ts.net",
    "x-forwarded-proto": "https",
    "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)",
}
HTML = {"accept": "text/html"}
PIN = "246810"
LOCAL_HOSTS = ("127.0.0.1:8000", "localhost:8000")


# --- deciding what is local -----------------------------------------------------------------


def test_the_pcs_own_browser_is_local() -> None:
    assert is_local("127.0.0.1:8000", {}, LOCAL_HOSTS)
    assert is_local("localhost:8000", {"user-agent": "x"}, LOCAL_HOSTS)


@pytest.mark.parametrize(
    ("host", "headers"),
    [
        ("my-pc.tail1234.ts.net", {}),  # Tailscale keeps the phone's Host
        ("127.0.0.1:8000", {"x-forwarded-for": "100.1.2.3"}),  # any proxy in between
        ("127.0.0.1:8000", {"x-forwarded-host": "my-pc.tail1234.ts.net"}),
        ("127.0.0.1:8000", {"tailscale-user-login": "someone@example.com"}),
        ("evil.example:8000", {}),  # DNS rebinding
    ],
)
def test_anything_through_a_proxy_is_remote(host: str, headers: dict[str, str]) -> None:
    assert not is_local(host, headers, LOCAL_HOSTS)


# --- PIN ------------------------------------------------------------------------------------


def test_pin_is_stored_hashed_and_salted() -> None:
    first, second = hash_pin(PIN), hash_pin(PIN)
    assert PIN not in first
    assert first != second  # a new salt every time
    assert verify_pin(PIN, first)
    assert not verify_pin("246811", first)
    assert not verify_pin(PIN, "garbage")


def test_pin_rules() -> None:
    assert pin_problem("12345", 6)
    assert pin_problem(" 123456", 6)
    assert pin_problem("1" * 65, 6)
    assert pin_problem("123456", 6) is None


def test_lockout_after_too_many_wrong_pins(clock: FakeClock) -> None:
    lockout = Lockout(RemoteSettings(max_attempts=3, lockout_minutes=15), clock)
    for _ in range(2):
        lockout.failed()
    assert lockout.locked_until() is None
    lockout.failed()
    assert lockout.locked_until() is not None
    clock.advance(minutes=15)
    assert lockout.locked_until() is None


def test_device_label() -> None:
    assert device_label(PHONE_HEADERS["user-agent"]) == "iPhone"
    assert device_label("curl/8") == "Unknown device"


def test_env_file_can_remove_a_key(tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_text("# comment\nA=1\nB=2\n", encoding="utf-8")
    update_env_file(env, {"A": None})
    assert env.read_text(encoding="utf-8") == "# comment\nB=2\n"


# --- the app --------------------------------------------------------------------------------


@pytest.fixture
def app_and_pc(settings: Settings, clock: FakeClock) -> Iterator[tuple[object, TestClient]]:
    app = create_app(settings, clock=clock, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as pc:
        yield app, pc


@pytest.fixture
def pc(app_and_pc: tuple[object, TestClient]) -> TestClient:
    return app_and_pc[1]


@pytest.fixture
def phone(app_and_pc: tuple[object, TestClient]) -> Iterator[TestClient]:
    with TestClient(
        app_and_pc[0],  # type: ignore[arg-type]
        base_url=PHONE,
        headers=PHONE_HEADERS,
        follow_redirects=False,
    ) as client:
        yield client


def _token(html: str) -> str:
    found = re.search(r'name="token" value="([^"]+)"', html)
    assert found
    return found.group(1)


def _set_pin(pc: TestClient, pin: str = PIN, again: str | None = None) -> object:
    token = _token(pc.get("/settings").text)
    return pc.post("/remote/pin", data={"token": token, "pin": pin, "pin_again": again or pin})


def _sign_in(phone: TestClient, pin: str = PIN, next_path: str = "/library") -> object:
    return phone.post("/pin", data={"pin": pin, "next": next_path})


def test_pc_never_asks_for_the_pin(pc: TestClient) -> None:
    _set_pin(pc)
    assert pc.get("/library").status_code == 200
    assert pc.get("/pin").status_code == 303  # nothing to do here: back to the app


def test_phone_is_sent_to_the_pin_page(phone: TestClient) -> None:
    resp = phone.get("/library", headers=HTML)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/pin?next=%2Flibrary"
    # Background requests (the feed's fetch calls) get a plain refusal.
    assert phone.get("/health").status_code == 401
    assert phone.post("/feed/action").status_code == 401


def test_phone_access_is_off_until_a_pin_is_set(phone: TestClient) -> None:
    page = phone.get("/pin")
    assert "Phone access is off" in page.text
    assert _sign_in(phone, "anything").status_code == 403


def test_pin_saved_only_as_a_hash(pc: TestClient, settings: Settings) -> None:
    assert _set_pin(pc).headers["location"] == "/settings?notice=pin_saved#phone"
    env = settings.env_path.read_text(encoding="utf-8")
    assert "FEALTY_REMOTE__PIN_HASH=scrypt." in env
    assert PIN not in env


def test_pin_must_be_repeated_and_long_enough(pc: TestClient, settings: Settings) -> None:
    assert "different" in _set_pin(pc, PIN, "135791").text
    assert "at least 6" in _set_pin(pc, "123").text
    assert not settings.env_path.exists()


def test_right_pin_signs_the_phone_in(
    pc: TestClient, phone: TestClient, settings: Settings
) -> None:
    _set_pin(pc)
    resp = _sign_in(phone)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/library"
    cookie = resp.headers["set-cookie"]
    assert f"{COOKIE_NAME}=" in cookie
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert phone.get("/library").status_code == 200
    # Only a hash of the cookie is stored: a copy of the database can't sign anyone in.
    token = phone.cookies[COOKIE_NAME]
    db = sqlite3.connect(settings.database.path)
    rows = db.execute("SELECT token_hash, label FROM remote_session").fetchall()
    db.close()
    assert rows
    assert rows[0][1] == "iPhone"
    assert all(token not in r[0] for r in rows)


def test_wrong_pins_lock_sign_in(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    for _ in range(RemoteSettings().max_attempts):
        assert _sign_in(phone, "000000").status_code == 401
    # Locked: even the right PIN is refused for now.
    resp = _sign_in(phone)
    assert resp.status_code == 403
    assert "Too many wrong PINs" in resp.text


def test_after_sign_in_only_paths_of_this_app(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    assert _sign_in(phone, next_path="//evil.example/x").headers["location"] == "/"
    phone.cookies.clear()
    assert _sign_in(phone, next_path="https://evil.example").headers["location"] == "/"


def test_setup_updates_and_google_stay_on_the_pc(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    _sign_in(phone)
    for path in ("/setup", "/auth/login"):
        resp = phone.get(path)
        assert resp.status_code == 403, path
        assert "Do this on the PC" in resp.text
    for path in ("/updates/check", "/updates/install", "/auth/disconnect", "/remote/signout-all"):
        assert phone.post(path, data={"token": "x"}).status_code == 403, path
    # The phone's Settings page doesn't offer to change the PIN.
    page = phone.get("/settings").text
    assert "You're on another device" in page
    assert 'action="/remote/pin"' not in page


def test_sign_out_everywhere_from_the_pc(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    _sign_in(phone)
    assert "iPhone" in pc.get("/settings").text  # listed as a signed-in device
    token = _token(pc.get("/settings").text)
    assert pc.post("/remote/signout-all", data={"token": token}).status_code == 303
    assert phone.get("/library", headers=HTML).headers["location"].startswith("/pin")


def test_new_pin_signs_devices_out(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    _sign_in(phone)
    _set_pin(pc, "975310")
    assert phone.get("/library", headers=HTML).status_code == 303
    assert _sign_in(phone).status_code == 401  # the old PIN no longer works


def test_turning_phone_access_off(pc: TestClient, phone: TestClient, settings: Settings) -> None:
    _set_pin(pc)
    _sign_in(phone)
    token = _token(pc.get("/settings").text)
    assert pc.post("/remote/pin/remove", data={"token": token}).status_code == 303
    assert "FEALTY_REMOTE__PIN_HASH" not in settings.env_path.read_text(encoding="utf-8")
    assert phone.get("/library", headers=HTML).status_code == 303
    assert "Phone access is off" in phone.get("/pin").text


def test_phone_signs_itself_out(pc: TestClient, phone: TestClient) -> None:
    _set_pin(pc)
    _sign_in(phone)
    resp = phone.post("/pin/signout")
    assert resp.headers["location"] == "/pin"
    phone.cookies.clear()
    assert phone.get("/library", headers=HTML).status_code == 303


def test_session_expires(pc: TestClient, phone: TestClient, clock: FakeClock) -> None:
    _set_pin(pc)
    _sign_in(phone)
    clock.now = clock.now.replace(year=clock.now.year + 1)
    assert isinstance(clock.now, datetime)
    assert phone.get("/library", headers=HTML).status_code == 303


def test_home_screen_app_files(pc: TestClient, phone: TestClient) -> None:
    page = pc.get("/library").text
    assert 'rel="manifest" href="/static/manifest.webmanifest"' in page
    assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png"' in page
    # The phone needs them before the PIN, to show the sign-in page and add the app.
    manifest = phone.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["display"] == "standalone"
    for icon in manifest.json()["icons"]:
        assert phone.get(icon["src"]).status_code == 200
    assert phone.get("/static/apple-touch-icon.png").status_code == 200


def test_pages_load_the_sharper_thumbnails_script(pc: TestClient, phone: TestClient) -> None:
    assert '<script src="/static/thumbs.js" defer></script>' in pc.get("/library").text
    assert phone.get("/static/thumbs.js").status_code == 200
