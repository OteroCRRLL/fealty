from __future__ import annotations

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session, sessionmaker

from mytube.catalog import parse_video
from mytube.comments import ORDER_NEWEST, CommentService
from mytube.config import CommentSettings, QuotaSettings, Settings
from mytube.google_auth import Credentials, GoogleOAuth, TokenStore
from mytube.models import Channel, Video
from mytube.quota import QuotaTracker
from mytube.youtube import REASON_NO_API_KEY, YouTubeApiError, YouTubeClient
from tests import fakes
from tests.conftest import FakeClock


@pytest.fixture
def service(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> CommentService:
    fakes.mock_token(router, fakes.token_ok(expires_in=10**6))
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)
    yt = YouTubeClient(http, Credentials(oauth, store), quota, api_key="KEY")
    return CommentService(yt, sessions, CommentSettings(page_size=2), clock)


def test_catalog_keeps_likes_and_comment_count() -> None:
    v = parse_video(fakes.video_item("a1", likes=1234, comments=56))
    assert v is not None
    assert (v.like_count, v.comment_count) == (1234, 56)
    hidden = parse_video(fakes.video_item("a2"))  # likes hidden by the creator
    assert hidden is not None
    assert hidden.like_count is None


def test_threads_page(service: CommentService, router: respx.Router) -> None:
    creator_reply = fakes.comment("r1", "Thanks!", author="Creator", author_channel="UCcreator")
    route = router.get(fakes.COMMENT_THREADS_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    fakes.comment_thread(
                        fakes.comment("c1", "First\nline two", likes=12), 1, [creator_reply]
                    ),
                    fakes.comment_thread(
                        fakes.comment("c2", updated="2026-11-21T10:00:00Z"), 9, []
                    ),
                ],
                "nextPageToken": "NEXT",
            },
        )
    )
    page = service.threads("vid1", "UCcreator", ORDER_NEWEST, None)
    params = route.calls.last.request.url.params
    assert params["videoId"] == "vid1"
    assert params["order"] == "time"
    assert params["maxResults"] == "2"
    assert "pageToken" not in params
    assert page.next_page == "NEXT"
    first, second = page.items
    assert first.comment.text == "First\nline two"
    assert first.comment.likes == 12
    assert not first.comment.by_creator
    assert first.replies[0].by_creator
    assert second.comment.edited
    assert second.reply_count == 9
    service.threads("vid1", None, "bogus", "NEXT")
    params = route.calls.last.request.url.params
    assert params["order"] == "relevance"  # unknown order: top comments
    assert params["pageToken"] == "NEXT"


def test_replies_page(service: CommentService, router: respx.Router) -> None:
    route = router.get(fakes.COMMENTS_URL).mock(
        return_value=httpx.Response(200, json={"items": [fakes.comment("r1"), fakes.comment("r2")]})
    )
    page = service.replies("c1", None, None)
    assert route.calls.last.request.url.params["parentId"] == "c1"
    assert [c.id for c in page.items] == ["r1", "r2"]
    assert page.next_page is None


def test_comments_turned_off(service: CommentService, router: respx.Router) -> None:
    router.get(fakes.COMMENT_THREADS_URL).mock(
        return_value=fakes.api_error(403, "commentsDisabled")
    )
    with pytest.raises(YouTubeApiError) as exc:
        service.threads("vid1", None, "relevance", None)
    assert exc.value.reason == "commentsDisabled"


def test_refresh_stats_saves_current_numbers(
    service: CommentService, sessions: sessionmaker[Session], router: respx.Router, clock: FakeClock
) -> None:
    with sessions.begin() as s:
        s.add(Channel(id="UC1", title="One"))
        s.add(Video(id="vid1", channel_id="UC1", title="t", published_at=clock(), view_count=5))
    router.get(fakes.VIDEOS_URL).mock(
        return_value=httpx.Response(
            200, json={"items": [fakes.video_item("vid1", views=900, likes=80, comments=7)]}
        )
    )
    stats = service.refresh_stats("vid1")
    assert stats is not None
    assert (stats.views, stats.likes, stats.comments) == (900, 80, 7)
    with sessions() as s:
        row = s.get(Video, "vid1")
        assert row is not None
        assert (row.view_count, row.like_count, row.comment_count) == (900, 80, 7)


def test_comments_use_the_api_key_in_a_header(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)
    yt = YouTubeClient(http, Credentials(oauth, store), quota, api_key="KEY123")
    route = router.get(fakes.COMMENT_THREADS_URL).mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    CommentService(yt, sessions, CommentSettings(), clock).threads("vid1", None, "relevance", None)
    request = route.calls.last.request
    assert request.headers["X-Goog-Api-Key"] == "KEY123"
    assert "Authorization" not in request.headers  # no login needed (none was stored)
    assert "KEY123" not in str(request.url)  # never in the URL, so never in a log
    assert quota.used_today() == 1


def test_comments_without_api_key_call_nothing(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> None:
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=100), clock)
    yt = YouTubeClient(http, Credentials(oauth, store), quota)
    route = router.get(fakes.COMMENT_THREADS_URL)
    with pytest.raises(YouTubeApiError) as exc:
        CommentService(yt, sessions, CommentSettings(), clock).threads("v", None, "relevance", None)
    assert exc.value.reason == REASON_NO_API_KEY
    assert not route.called
