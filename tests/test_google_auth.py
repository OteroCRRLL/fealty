from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import Settings
from fealty.google_auth import (
    AuthRevokedError,
    Credentials,
    GoogleOAuth,
    NotConnectedError,
    OAuthError,
    TokenStore,
)
from fealty.models import OAuthToken
from tests import fakes
from tests.conftest import FakeClock


@pytest.fixture
def oauth(google_settings: Settings, http: httpx.Client) -> GoogleOAuth:
    return GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)


@pytest.fixture
def store(sessions: sessionmaker[Session], clock: FakeClock) -> TokenStore:
    return TokenStore(sessions, Fernet.generate_key().decode(), clock)


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_login_url_requests_offline_readonly_access_with_pkce(oauth: GoogleOAuth) -> None:
    q = _query(oauth.begin_login())
    assert q["client_id"] == "test-client-id"
    assert q["redirect_uri"] == "http://127.0.0.1:8000/auth/callback"
    assert q["scope"] == "https://www.googleapis.com/auth/youtube.readonly"
    assert q["access_type"] == "offline"
    assert q["prompt"] == "consent"
    assert q["code_challenge_method"] == "S256"
    assert q["state"]


def test_finish_login_sends_matching_pkce_verifier(
    oauth: GoogleOAuth, router: respx.Router
) -> None:
    route = fakes.mock_token(router, fakes.token_ok(refresh_token="refresh-1"))
    q = _query(oauth.begin_login())
    token = oauth.finish_login(q["state"], "auth-code")
    assert token.refresh_token == "refresh-1"
    sent = parse_qs(route.calls.last.request.content.decode())
    verifier = sent["code_verifier"][0]
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert expected.decode() == q["code_challenge"]
    assert sent["code"] == ["auth-code"]
    assert sent["client_secret"] == ["test-client-secret"]


def test_finish_login_rejects_unknown_state(oauth: GoogleOAuth) -> None:
    with pytest.raises(OAuthError, match="state"):
        oauth.finish_login("forged-state", "code")


def test_state_can_only_be_used_once(oauth: GoogleOAuth, router: respx.Router) -> None:
    fakes.mock_token(router, fakes.token_ok(refresh_token="r"), fakes.token_ok(refresh_token="r"))
    state = _query(oauth.begin_login())["state"]
    oauth.finish_login(state, "code")
    with pytest.raises(OAuthError):
        oauth.finish_login(state, "code")


def test_refresh_invalid_grant_raises_revoked(oauth: GoogleOAuth, router: respx.Router) -> None:
    fakes.mock_token(router, fakes.token_invalid_grant())
    with pytest.raises(AuthRevokedError):
        oauth.refresh("old-refresh")


def test_refresh_token_is_encrypted_at_rest(
    store: TokenStore, sessions: sessionmaker[Session]
) -> None:
    store.save("super-secret-refresh-token", "scope")
    with sessions() as s:
        raw = s.scalars(select(OAuthToken)).one().refresh_token_enc
    assert b"super-secret-refresh-token" not in raw
    assert store.load() == "super-secret-refresh-token"


def test_wrong_key_cannot_read_token(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    TokenStore(sessions, Fernet.generate_key().decode(), clock).save("tok", "s")
    other = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    assert other.load() is None


def test_credentials_cache_access_token(
    oauth: GoogleOAuth, store: TokenStore, router: respx.Router
) -> None:
    store.save("refresh-1", "s")
    route = fakes.mock_token(router, fakes.token_ok("access-A"), fakes.token_ok("access-B"))
    creds = Credentials(oauth, store)
    assert creds.access_token() == "access-A"
    assert creds.access_token() == "access-A"
    assert route.call_count == 1
    assert creds.access_token(force_refresh=True) == "access-B"


def test_revoked_refresh_token_marks_reconnect_needed(
    oauth: GoogleOAuth, store: TokenStore, router: respx.Router, clock: FakeClock
) -> None:
    store.save("refresh-1", "s")
    clock.advance(days=7)
    fakes.mock_token(router, fakes.token_invalid_grant())
    creds = Credentials(oauth, store)
    with pytest.raises(NotConnectedError):
        creds.access_token()
    status = store.status()
    assert status.needs_reconnect
    assert not status.connected
    assert "invalid_grant" in (status.last_refresh_error or "")
    # No further refresh attempts with a token Google already rejected.
    with pytest.raises(NotConnectedError):
        creds.access_token()


def test_new_login_clears_reconnect_flag(store: TokenStore) -> None:
    store.save("r1", "s")
    store.mark_revoked("invalid_grant")
    store.save("r2", "s")
    assert store.status().connected
    assert store.load() == "r2"


def test_no_token_means_not_connected(oauth: GoogleOAuth, store: TokenStore) -> None:
    with pytest.raises(NotConnectedError):
        Credentials(oauth, store).access_token()
    assert not store.status().connected
