"""Google OAuth 2.0 (authorization code + PKCE) and encrypted refresh-token storage."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session, sessionmaker

from fealty.clock import Clock, utcnow
from fealty.config import GoogleSettings
from fealty.models import DEFAULT_USER_ID, OAuthToken

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPES = ("https://www.googleapis.com/auth/youtube.readonly",)

# A login must be completed within this time after clicking "Connect".
PENDING_LOGIN_TTL_SECONDS = 600
# Refresh the access token this many seconds before Google says it expires.
ACCESS_TOKEN_EXPIRY_MARGIN_SECONDS = 60


class OAuthError(RuntimeError):
    """Google answered an OAuth request with an error."""


class AuthRevokedError(OAuthError):
    """The refresh token is no longer valid (revoked, expired or app in testing mode)."""


class NotConnectedError(RuntimeError):
    """There is no usable Google connection; the user must log in."""


@dataclass(frozen=True)
class TokenResponse:
    access_token: str
    expires_in: int
    refresh_token: str | None
    scope: str


@dataclass(frozen=True)
class PendingLogin:
    verifier: str
    created: float


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class GoogleOAuth:
    """Talks to Google's OAuth endpoints. Holds no user state except pending logins."""

    def __init__(self, settings: GoogleSettings, redirect_uri: str, http: httpx.Client) -> None:
        self._settings = settings
        self._redirect_uri = redirect_uri
        self._http = http
        self._pending: dict[str, PendingLogin] = {}
        self._lock = threading.Lock()

    def begin_login(self) -> str:
        """Return the Google URL to send the browser to."""
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        with self._lock:
            self._drop_expired()
            self._pending[state] = PendingLogin(verifier=verifier, created=time.monotonic())
        params = {
            "client_id": self._settings.client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",  # we need a refresh token
            "prompt": "consent",  # always return a refresh token, even on re-login
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": _pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def finish_login(self, state: str, code: str) -> TokenResponse:
        with self._lock:
            self._drop_expired()
            pending = self._pending.pop(state, None)
        if pending is None:
            raise OAuthError("Unknown or expired login attempt (state mismatch).")
        return self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect_uri,
                "code_verifier": pending.verifier,
            }
        )

    def refresh(self, refresh_token: str) -> TokenResponse:
        return self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def revoke(self, token: str) -> None:
        """Best effort: a failure here must not block a local disconnect."""
        try:
            resp = self._http.post(REVOKE_URL, data={"token": token})
            log.info("oauth token revoke", extra={"status": resp.status_code})
        except httpx.HTTPError as exc:
            log.warning("oauth token revoke failed", extra={"error": str(exc)})

    def _token_request(self, data: dict[str, str]) -> TokenResponse:
        payload = {
            **data,
            "client_id": self._settings.client_id,
            "client_secret": self._settings.client_secret.get_secret_value(),
        }
        grant = data["grant_type"]
        resp = self._http.post(TOKEN_URL, data=payload)
        if resp.status_code != 200:
            error, description = _parse_error(resp)
            log.warning(
                "oauth token request failed",
                extra={"grant": grant, "status": resp.status_code, "error": error},
            )
            if error == "invalid_grant":
                raise AuthRevokedError(f"{error}: {description}")
            raise OAuthError(f"{resp.status_code} {error}: {description}")
        body = resp.json()
        log.info(
            "oauth token request ok",
            extra={"grant": grant, "has_refresh_token": "refresh_token" in body},
        )
        return TokenResponse(
            access_token=body["access_token"],
            expires_in=int(body.get("expires_in", 3600)),
            refresh_token=body.get("refresh_token"),
            scope=body.get("scope", ""),
        )

    def _drop_expired(self) -> None:
        now = time.monotonic()
        expired = [
            s for s, p in self._pending.items() if now - p.created > PENDING_LOGIN_TTL_SECONDS
        ]
        for state in expired:
            del self._pending[state]


def _parse_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        body = resp.json()
    except ValueError:
        return "http_error", resp.text[:200]
    return str(body.get("error", "unknown")), str(body.get("error_description", ""))


@dataclass(frozen=True)
class ConnectionStatus:
    connected: bool
    needs_reconnect: bool
    connected_since: datetime | None
    last_refresh_ok_at: datetime | None
    last_refresh_error: str | None
    last_refresh_error_at: datetime | None


class TokenStore:
    """Persists the refresh token, encrypted with the key from .env."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        key: str,
        clock: Clock = utcnow,
        user_id: int = DEFAULT_USER_ID,
    ) -> None:
        self._sessions = session_factory
        self._fernet = Fernet(key.encode("ascii"))
        self._clock = clock
        self._user_id = user_id

    def save(self, refresh_token: str, scope: str) -> None:
        enc = self._fernet.encrypt(refresh_token.encode("utf-8"))
        with self._sessions.begin() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is None:
                row = OAuthToken(user_id=self._user_id, refresh_token_enc=enc)
                s.add(row)
            row.refresh_token_enc = enc
            row.scope = scope
            row.created_at = self._clock()
            row.last_refresh_ok_at = self._clock()
            row.last_refresh_error = None
            row.last_refresh_error_at = None

    def load(self) -> str | None:
        with self._sessions() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is None or row.last_refresh_error is not None:
                return None
            enc = row.refresh_token_enc
        try:
            return self._fernet.decrypt(enc).decode("utf-8")
        except InvalidToken:
            log.error("stored refresh token cannot be decrypted (token_key changed?)")
            return None

    def mark_refresh_ok(self) -> None:
        with self._sessions.begin() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is not None:
                row.last_refresh_ok_at = self._clock()

    def mark_revoked(self, reason: str) -> None:
        with self._sessions.begin() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is None:
                return
            row.last_refresh_error = reason
            row.last_refresh_error_at = self._clock()
            age_days = (self._clock() - row.created_at).total_seconds() / 86400
        # This is how we will detect the "7-day expiry" problem, if it happens.
        log.error(
            "google refresh token rejected",
            extra={"reason": reason, "token_age_days": round(age_days, 2)},
        )

    def delete(self) -> None:
        with self._sessions.begin() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is not None:
                s.delete(row)

    def status(self) -> ConnectionStatus:
        with self._sessions() as s:
            row = s.get(OAuthToken, self._user_id)
            if row is None:
                return ConnectionStatus(False, False, None, None, None, None)
            revoked = row.last_refresh_error is not None
            return ConnectionStatus(
                connected=not revoked,
                needs_reconnect=revoked,
                connected_since=row.created_at,
                last_refresh_ok_at=row.last_refresh_ok_at,
                last_refresh_error=row.last_refresh_error,
                last_refresh_error_at=row.last_refresh_error_at,
            )


class Credentials:
    """Hands out a valid access token, refreshing it when needed. Thread-safe."""

    def __init__(self, oauth: GoogleOAuth, store: TokenStore) -> None:
        self._oauth = oauth
        self._store = store
        self._lock = threading.Lock()
        self._access_token: str | None = None
        self._expires_at = 0.0

    def access_token(self, force_refresh: bool = False) -> str:
        with self._lock:
            if (
                not force_refresh
                and self._access_token
                and time.monotonic() < self._expires_at - ACCESS_TOKEN_EXPIRY_MARGIN_SECONDS
            ):
                return self._access_token
            refresh_token = self._store.load()
            if refresh_token is None:
                raise NotConnectedError("Not connected to Google.")
            try:
                token = self._oauth.refresh(refresh_token)
            except AuthRevokedError as exc:
                self._access_token = None
                self._store.mark_revoked(str(exc))
                raise NotConnectedError("Google connection expired; please reconnect.") from exc
            self._store.mark_refresh_ok()
            self.set_access_token(token)
            return token.access_token

    def set_access_token(self, token: TokenResponse) -> None:
        self._access_token = token.access_token
        self._expires_at = time.monotonic() + token.expires_in

    def forget(self) -> None:
        with self._lock:
            self._access_token = None
            self._expires_at = 0.0
