from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from fealty import db
from fealty.config import GoogleSettings, Settings
from fealty.google_auth import REVOKE_URL
from fealty.logging_setup import setup_logging
from fealty.models import Channel, Subscription, Video
from fealty.web.app import create_app
from tests import fakes
from tests.conftest import LOCAL, FakeClock

HEAD_REVISION = db.head_revision()


# --- Without Google configured -------------------------------------------------------------


def test_health_reports_db_ok_and_head_revision(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url=LOCAL) as client:
        body = client.get("/health").json()
    # The desktop shortcut uses "app" to tell Fealty from another program on the same port.
    assert body["app"] == "fealty"
    assert body["db_ok"] is True
    assert body["db_revision"] == HEAD_REVISION
    assert body["google"] == "missing"
    assert settings.database.path.is_file()


def test_index_explains_missing_google_setup(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url=LOCAL) as client:
        resp = client.get("/status")
    assert resp.status_code == 200
    assert "Google is not configured yet" in resp.text
    assert "http://127.0.0.1:8000/auth/callback" in resp.text


def test_startup_is_idempotent(settings: Settings) -> None:
    for _ in range(2):
        with TestClient(create_app(settings), base_url=LOCAL) as client:
            assert client.get("/health").json()["db_ok"] is True
    assert db.current_revision(db.make_engine(settings.database.path)) == HEAD_REVISION


def test_invalid_token_key_is_reported(settings: Settings) -> None:
    settings.google = GoogleSettings(
        client_id="id",
        client_secret=SecretStr("secret"),
        token_key=SecretStr("not-a-fernet-key"),
    )
    with TestClient(create_app(settings), base_url=LOCAL) as client:
        assert client.get("/health").json()["google"] == "bad_key"
        assert "not a valid key" in client.get("/status").text


def test_unknown_notice_is_ignored(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url=LOCAL) as client:
        resp = client.get("/status?notice=<script>alert(1)</script>")
    assert "<script>alert(1)" not in resp.text


@pytest.mark.usefixtures("_restore_root_logger")
def test_requests_are_logged_without_query_string(settings: Settings) -> None:
    setup_logging(settings.logging)
    with TestClient(create_app(settings), base_url=LOCAL) as client:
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
    router.get(fakes.PLAYLIST_ITEMS_URL, name="playlists").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    router.get(fakes.RSS_FEED_URL, name="rss").mock(return_value=fakes.rss_feed([]))
    app = create_app(google_settings, http=http, clock=clock, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as c:
        yield c


def _login(client: TestClient, router: respx.Router) -> httpx.Response:
    fakes.mock_token(router, fakes.token_ok("access-1", refresh_token="refresh-1"))
    google_url = client.get("/auth/login").headers["location"]
    state = parse_qs(urlparse(google_url).query)["state"][0]
    return client.get(f"/auth/callback?state={state}&code=the-code")


def test_not_connected_shows_connect_button(client: TestClient) -> None:
    assert "Connect with Google" in client.get("/status").text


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
    assert resp.headers["location"] == "/status?notice=connected"
    page = client.get("/status").text
    assert "Connected since" in page
    assert "Your channels (2)" in page
    # Sorted case-insensitively.
    assert page.index("alpha channel") < page.index("Zeta channel")
    # 1 subscriptions page + 1 (empty) playlist page per channel; the first pass reads the
    # free RSS feeds.
    assert "3 / 100 units used" in page
    assert "2 channels, 0 videos" in page  # catalog run summary
    assert client.get("/health").json()["google_connected"] is True


def test_manual_sync_picks_up_new_subscription(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One")]])
    _login(client, router)
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One"), fakes.sub_item("UC2", "Two")]])
    resp = client.post("/sync/subscriptions")
    assert resp.headers["location"] == "/status?notice=synced"
    page = client.get("/status").text
    assert "Your channels (2)" in page
    assert "2 channels (+1 / -0)" in page


def test_login_cancelled_by_user(client: TestClient) -> None:
    resp = client.get("/auth/callback?error=access_denied&state=x")
    assert resp.headers["location"] == "/status?notice=login_cancelled"


def test_login_with_forged_state_fails(client: TestClient) -> None:
    resp = client.get("/auth/callback?state=forged&code=c")
    assert resp.headers["location"] == "/status?notice=login_failed"
    assert "Not connected" in client.get("/status").text


def test_sync_when_not_connected(client: TestClient) -> None:
    assert client.post("/sync/subscriptions").headers["location"] == "/status?notice=not_connected"


def test_quota_error_is_reported(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(403, "quotaExceeded"))
    assert client.post("/sync/subscriptions").headers["location"] == "/status?notice=quota"


def test_expired_connection_asks_to_reconnect(
    client: TestClient, router: respx.Router, clock: FakeClock
) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    clock.advance(days=7)
    # Force a refresh: the API rejects the cached access token, and Google rejects the refresh.
    router.get(fakes.SUBSCRIPTIONS_URL).mock(return_value=fakes.api_error(401, "authError"))
    fakes.mock_token(router, fakes.token_invalid_grant())
    assert client.post("/sync/subscriptions").headers["location"] == "/status?notice=not_connected"
    page = client.get("/status").text
    assert "stopped working" in page
    assert "Connect with Google" in page


def test_disconnect_revokes_and_forgets(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    revoke = router.post(REVOKE_URL).mock(return_value=httpx.Response(200))
    assert client.post("/auth/disconnect").headers["location"] == "/status?notice=disconnected"
    assert revoke.call_count == 1
    assert "Not connected" in client.get("/status").text


def test_disconnect_deletes_the_subscription_list(client: TestClient, router: respx.Router) -> None:
    # YouTube's policies (III.D.2): account data goes within 7 days of disconnecting.
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One")]])
    _login(client, router)
    router.post(REVOKE_URL).mock(return_value=httpx.Response(200))
    engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(Subscription)) == 1
    client.post("/auth/disconnect")
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(Subscription)) == 0


# --- Feed ----------------------------------------------------------------------------------


def _connect_with_videos(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One"), fakes.sub_item("UC2", "Two")]])
    # UC1 has 5 videos; other playlists stay empty (route defined in the client fixture).
    router.routes["playlists"].mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "items": [{"contentDetails": {"videoId": f"a{i}"}} for i in range(5)]
                if request.url.params["playlistId"] == "UULF1"
                else []
            },
        )
    )
    router.routes["rss"].mock(
        side_effect=lambda request: fakes.rss_feed(
            [f"a{i}" for i in range(5)] if request.url.params["playlist_id"] == "UULF1" else []
        )
    )
    fakes.mock_videos(router, [fakes.video_item(f"a{i}", title=f"Alpha {i}") for i in range(5)])
    _login(client, router)


def test_feed_page_sends_you_to_connect_first(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup"


def test_feed_is_stable_and_refresh_never_repeats(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    assert 'id="refresh"' in client.get("/").text
    first = client.get("/feed/current?session=tab-12345678").text
    assert first.count('class="card"') == 5
    assert "Alpha" in first
    assert "10:30" in first  # duration badge
    assert 'data-index="1" data-total="1"' in first
    # Coming back to the page shows the same feed.
    assert client.get("/feed/current?session=tab-12345678").text == first
    # All 5 videos were seen in this session: Refresh starts the session over.
    second = client.get("/feed/new?session=tab-12345678").text
    assert "seen everything in this session" in second


def test_opening_a_video_returns_its_replacement(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    first = client.get("/feed/current?session=tab-12345678").text
    feed_id = first.split('data-feed-id="')[1].split('"')[0]
    video_id = first.split('data-video="')[1].split('"')[0]
    form = {"session": "tab-12345678", "feed_id": feed_id, "video_id": video_id}
    resp = client.post("/feed/opened", data=form)
    # Only 5 videos exist and all are on screen: nothing left to replace it with.
    assert resp.status_code == 204
    # Look for the card, not the bare id: random feed ids (hex) can contain "a0".
    assert f'data-video="{video_id}"' not in client.get("/feed/current?session=tab-12345678").text
    assert client.post("/feed/opened", data={**form, "feed_id": "bad"}).status_code == 400


def test_feed_history_navigation(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    client.get("/feed/current?session=tab-12345678")
    client.get("/feed/new?session=tab-12345678")
    assert (
        'data-index="1" data-total="1"'
        in client.get("/feed/view?session=tab-12345678&index=1").text
    )
    assert client.get("/feed/view?session=tab-12345678&index=9").status_code == 404


def test_feed_rejects_bad_session(client: TestClient) -> None:
    assert client.get("/feed/current?session=bad id").status_code == 400
    assert client.get("/feed/new?session=bad id").status_code == 400


def test_boost_button_toggles(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    resp = client.post("/channels/UC1/boost", data={"boosted": "1"})
    assert resp.headers["location"] == "/status#channels"
    assert 'class="star on"' in client.get("/status").text
    client.post("/channels/UC1/boost", data={"boosted": "0"})
    assert 'class="star on"' not in client.get("/status").text
    resp = client.post("/channels/UCnope/boost", data={"boosted": "1"})
    assert resp.headers["location"] == "/status?notice=unknown_channel"


# --- Player and library --------------------------------------------------------------------


def test_watch_page_plays_and_resumes(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    page = client.get("/watch/a1").text
    assert "Alpha 1" in page
    assert 'id="player"' in page
    assert "https://www.youtube.com/iframe_api" in page
    assert client.post(
        "/watch/a1/progress", data={"position": "120", "duration": "630"}
    ).json() == {"watched": False}
    page = client.get("/watch/a1").text
    assert "const START_AT = 120;" in page
    assert "resumed at 2:00" in page
    feed_page = client.get("/").text
    assert "Continue watching" in feed_page
    assert client.post(
        "/watch/a1/progress", data={"position": "600", "duration": "630"}
    ).json() == {"watched": True}
    assert "✓ Watched" in client.get("/watch/a1").text


def test_watch_unknown_video_is_404(client: TestClient) -> None:
    assert client.get("/watch/nope").status_code == 404


def test_not_embeddable_video_shows_open_in_youtube(
    client: TestClient, router: respx.Router
) -> None:
    fakes.mock_subscriptions(router, [[fakes.sub_item("UC1", "One")]])
    router.routes["playlists"].mock(
        return_value=httpx.Response(200, json={"items": [{"contentDetails": {"videoId": "x1"}}]})
    )
    fakes.mock_videos(router, [fakes.video_item("x1", embeddable=False)])
    _login(client, router)
    page = client.get("/watch/x1").text
    assert 'id="player"' not in page
    assert "can't be played inside Fealty" in page
    assert "iframe_api" not in page


def test_player_error_hides_deleted_video(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    assert client.post("/watch/a1/error", data={"code": "100"}).status_code == 204
    feeds = [client.get(f"/feed/new?session=tab-err0000{i}").text for i in range(3)]
    assert all('data-video="a1"' not in f for f in feeds)


def test_card_actions(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    first = client.get("/feed/current?session=tab-12345678").text
    feed_id = first.split('data-feed-id="')[1].split('"')[0]
    form = {"session": "tab-12345678", "feed_id": feed_id}
    assert (
        client.post("/feed/action", data={**form, "video_id": "a0", "action": "later"}).status_code
        == 204
    )
    # Only 5 videos, all on screen: nothing to replace them with.
    assert (
        client.post(
            "/feed/action", data={**form, "video_id": "a1", "action": "watched"}
        ).status_code
        == 204
    )
    assert (
        client.post("/feed/action", data={**form, "video_id": "a2", "action": "veto"}).status_code
        == 204
    )
    assert (
        client.post("/feed/action", data={**form, "video_id": "a3", "action": "bogus"}).status_code
        == 400
    )
    library = client.get("/library").text
    assert "Watch later (1)" in library
    assert "Watched (1)" in library
    assert "Hidden (1)" in library
    current = client.get("/feed/current?session=tab-12345678").text
    assert 'data-video="a1"' not in current
    assert 'data-video="a2"' not in current
    assert 'data-video="a0"' in current  # saved for later stays


def test_state_buttons_and_safe_redirect(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    resp = client.post("/videos/a1/state", data={"action": "veto", "next": "/watch/a1"})
    assert resp.headers["location"] == "/watch/a1"
    assert "Hidden (undo)" in client.get("/watch/a1").text
    resp = client.post("/videos/a1/state", data={"action": "unveto", "next": "//evil.example"})
    assert resp.headers["location"] == "/library"
    assert "Hide from feed" in client.get("/watch/a1").text


def test_static_stylesheet_is_served(client: TestClient) -> None:
    resp = client.get("/static/style.css")
    assert resp.status_code == 200
    assert ".grid" in resp.text


def test_hidden_attribute_wins_over_display_rules(client: TestClient) -> None:
    # Regression: `.fallback { display: flex }` overrode `hidden`, so the "can't be played"
    # panel covered every playing video and blocked its controls.
    css = client.get("/static/style.css").text
    assert "[hidden] { display: none !important; }" in css


# --- Guests --------------------------------------------------------------------------------


def test_status_page_has_guest_section(client: TestClient, router: respx.Router) -> None:
    assert client.post("/sync/guests").headers["location"] == "/status?notice=not_connected"
    _connect_with_videos(client, router)
    page = client.get("/status").text
    assert 'id="guests"' in page
    assert "Find guest channels" in page
    assert "None yet" in page


def test_dismiss_guest_route(client: TestClient) -> None:
    resp = client.post("/guests/UCX/dismiss", data={"dismissed": "1"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/status#guests"
    assert client.post("/guests/UCX/dismiss", data={"dismissed": "0"}).status_code == 303


def test_not_interested_on_a_regular_card_is_harmless(
    client: TestClient, router: respx.Router
) -> None:
    _connect_with_videos(client, router)
    first = client.get("/feed/current?session=tab-12345678").text
    feed_id = first.split('data-feed-id="')[1].split('"')[0]
    form = {"session": "tab-12345678", "feed_id": feed_id, "action": "not_interested"}
    assert client.post("/feed/action", data={**form, "video_id": "nope"}).status_code == 400
    assert client.post("/feed/action", data={**form, "video_id": "a1"}).status_code in (200, 204)


def test_icons_are_served_and_linked(client: TestClient) -> None:
    ico = client.get("/static/fealty.ico")
    assert ico.status_code == 200
    assert ico.content[:4] == b"\x00\x00\x01\x00"  # ICO header
    png = client.get("/static/favicon.png")
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    for page in ("/setup", "/library", "/settings", "/status"):
        assert 'rel="icon" href="/static/favicon.png"' in client.get(page).text, page


def test_feed_filters_from_query(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)  # 5 videos of 10:30 published 2026-11-01
    page = client.get("/").text
    assert 'id="filters"' in page
    assert "Short (under 15 min)" in page
    long_only = client.get("/feed/new?session=tab-12345678&duration=long").text
    assert 'class="card' not in long_only
    assert "Nothing left for these filters" in long_only
    short = client.get("/feed/new?session=tab-12345678&duration=short").text
    assert short.count('<article class="card') == 5
    # Unknown values are ignored instead of failing.
    assert (
        client.get("/feed/new?session=tab-other123&duration=zzz&new_only=maybe").status_code == 200
    )


def test_filter_change_releases_the_feed_on_screen(
    client: TestClient, router: respx.Router
) -> None:
    _connect_with_videos(client, router)  # 5 videos
    first = client.get("/feed/current?session=tab-12345678").text
    feed_id = first.split('data-feed-id="')[1].split('"')[0]
    # All 5 videos are on screen; a filter change releases them, so they can show again.
    again = client.get(f"/feed/new?session=tab-12345678&duration=short&release={feed_id}").text
    assert again.count('<article class="card') == 5
    assert "seen everything" not in again
    assert client.get("/feed/new?session=tab-12345678&release=not-a-feed").status_code == 200


def test_sidebar_on_every_page(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)
    for path in ("/", "/library", "/settings", "/status"):
        page = client.get(path).text
        assert 'class="sidebar"' in page, path
        assert f'class="side-link" href="{path}" title=' in page, path
        assert 'data-channel="UC1"' in page, path  # the channel list
        # YouTube's policies: the privacy policy is reachable from every page.
        assert 'href="https://oterocrrll.github.io/fealty/privacy.html"' in page, path
        # On phones the sidebar is a drawer, opened by the menu button over a backdrop.
        assert 'id="sidebar-backdrop"' in page, path
        assert 'aria-controls="sidebar"' in page, path
    # The filters are only on the feed page.
    assert 'id="filters"' in client.get("/").text
    assert 'id="filters"' not in client.get("/library").text


def test_channel_filter_from_query(client: TestClient, router: respx.Router) -> None:
    _connect_with_videos(client, router)  # 5 videos, all of channel UC1
    one = client.get("/feed/new?session=tab-12345678&channel=UC1").text
    assert one.count('<article class="card') == 5
    two = client.get("/feed/new?session=tab-87654321&channel=UC2").text
    assert '<article class="card' not in two
    assert "Nothing left for these filters" in two
    # A malformed channel id is ignored.
    bad = client.get("/feed/new?session=tab-other123&channel=x%20y").text
    assert bad.count('<article class="card') == 5


def test_watch_page_live_stats_and_comments_need_a_key(
    client: TestClient, router: respx.Router
) -> None:
    _connect_with_videos(client, router)
    page = client.get("/watch/a0").text
    assert 'id="comments"' in page
    fakes.mock_videos(router, [fakes.video_item("a0", views=5000, likes=321, comments=45)])
    assert client.get("/watch/a0/stats").json() == {
        "views": "5K views",
        "likes": "321",
        "comments": "45",
    }
    # Saved: the page now shows the likes without waiting for the API.
    assert '♥ <span id="stat-likes">321</span>' in client.get("/watch/a0").text
    # No API key in .env: a hint instead of an error, and no API call.
    assert "need a Google API key" in client.get("/watch/a0/comments").text
    assert client.get("/watch/unknown/comments").status_code == 404
    assert client.get("/watch/a0/comments?page=bad%20token").status_code == 400


def test_watch_comments_with_api_key(
    google_settings: Settings, http: httpx.Client, router: respx.Router, clock: FakeClock
) -> None:
    google_settings.google.api_key = SecretStr("KEY")
    router.get(fakes.PLAYLIST_ITEMS_URL, name="playlists").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    router.get(fakes.RSS_FEED_URL, name="rss").mock(return_value=fakes.rss_feed([]))
    app = create_app(google_settings, http=http, clock=clock, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        _connect_with_videos(client, router)
        threads = router.get(fakes.COMMENT_THREADS_URL)
        threads.mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        fakes.comment_thread(fakes.comment("c1", "Great <b>video</b>", likes=3), 7)
                    ],
                    "nextPageToken": "P2",
                },
            )
        )
        html = client.get("/watch/a0/comments?order=time").text
        assert "Great &lt;b&gt;video&lt;/b&gt;" in html  # comment text is escaped
        assert 'data-page="P2"' in html
        assert 'data-parent="c1"' in html  # 7 replies, none included: load on demand
        # Owner: opening the replies overlapped the UI. They must sit inside the text
        # column, not beside the comment as a third flex column.
        assert _ancestor_classes(html, "c-replies")[-1] == "c-main"
        threads.mock(return_value=fakes.api_error(403, "commentsDisabled"))
        assert "turned off" in client.get("/watch/a0/comments").text


def test_shelves_are_below_the_feed(client: TestClient, router: respx.Router) -> None:
    """Owner: "Continue watching" and "Watch later" go below the feed, not above it."""
    _connect_with_videos(client, router)
    client.post("/videos/a0/state", data={"action": "later", "next": "/"})
    client.post("/watch/a1/progress", data={"position": "60", "duration": "630"})
    page = client.get("/").text
    feed_at = page.index('id="feed"')
    assert feed_at < page.index("<h2>Continue watching</h2>") < page.index("<h2>Watch later</h2>")


def _ancestor_classes(html: str, target: str) -> list[str]:
    """Classes of the elements that enclose the first element with class ``target``."""
    from html.parser import HTMLParser

    void = {"img", "br", "input", "meta", "link", "hr", "source"}

    class Finder(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.stack: list[str] = []
            self.found: list[str] | None = None

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            cls = dict(attrs).get("class") or ""
            if self.found is None and target in cls.split():
                self.found = [c for c in self.stack if c]
            if tag not in void:
                self.stack.append(cls)

        def handle_endtag(self, tag: str) -> None:
            if tag not in void and self.stack:
                self.stack.pop()

    finder = Finder()
    finder.feed(html)
    assert finder.found is not None, f"no element with class {target!r}"
    return finder.found


def test_newest_page(settings: Settings, sessions: sessionmaker[Session], clock: FakeClock) -> None:
    with sessions.begin() as s:
        s.add(Channel(id="UC1", title="Chan One"))
        s.add(Subscription(user_id=1, channel_id="UC1", active=True))
        s.add(Video(id="new1", channel_id="UC1", title="Fresh upload", published_at=clock()))
        s.add(
            Video(
                id="old1",
                channel_id="UC1",
                title="Older upload",
                published_at=clock() - timedelta(days=3),
            )
        )
    with TestClient(create_app(settings, clock=clock), base_url=LOCAL) as client:
        page = client.get("/newest").text
        assert page.index("Fresh upload") < page.index("Older upload")
        assert 'href="/newest"' in client.get("/").text  # in the sidebar
        assert "Chan One" in client.get("/newest?channel=UC1").text


def test_the_quota_only_shows_near_the_limit(client: TestClient, router: respx.Router) -> None:
    """Most people don't need the quota: it shows from 80% of the daily budget (or when Google
    says it's used up), unless "Always show the quota" is on."""
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    quota = client.app.state.google.youtube.quota  # type: ignore[attr-defined]
    assert 'class="quota"' not in client.get("/library").text
    quota.record("videos.list", int(quota.budget * 0.8) - 1 - quota.used_today())
    assert 'class="quota"' not in client.get("/library").text  # just below 80%
    quota.record("videos.list", 1)
    assert 'class="quota"' in client.get("/library").text


def test_the_quota_shows_while_google_pauses_it(client: TestClient, router: respx.Router) -> None:
    """Google can say "used up" before our own count reaches 80%: show it then too."""
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    quota = client.app.state.google.youtube.quota  # type: ignore[attr-defined]
    assert quota.used_today() < quota.budget * 0.8
    quota.pause_until_reset()
    assert 'class="quota"' in client.get("/library").text


def test_the_quota_can_always_show(client: TestClient, router: respx.Router) -> None:
    fakes.mock_subscriptions(router, [[]])
    _login(client, router)
    client.app.state.settings.quota.always_show = True  # type: ignore[attr-defined]
    assert 'class="quota"' in client.get("/library").text
