"""Opening Fealty from another device (the phone), through Tailscale, with a PIN.

Fealty only listens on the PC's own address (127.0.0.1). The phone reaches it through
``tailscale serve``, a proxy inside the owner's private Tailscale network. Tailscale's proxy
(ipn/ipnlocal/serve.go) keeps the phone's Host (``<pc>.<tailnet>.ts.net``) and always sets
``X-Forwarded-For`` / ``X-Forwarded-Host``. A browser on the PC never sends those. So a request
is **local** only if its Host is the PC's own address and it carries no forwarding header;
everything else is **remote** and needs the PIN.

- The PIN is stored only as a scrypt hash (in ``.env``), never in plain text.
- After the PIN, the phone gets a random cookie. Only its SHA-256 is stored (``remote_session``),
  so a copy of the database can't be used to sign in.
- Too many wrong PINs lock remote sign-in for a while.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from fealty.clock import Clock
from fealty.config import RemoteSettings
from fealty.models import RemoteSession

log = logging.getLogger(__name__)

COOKIE_NAME = "fealty_remote"
# Headers only a proxy adds. Tailscale's own are stripped from incoming requests, and it
# overwrites X-Forwarded-For/-Host, so a phone can't remove or fake them.
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "tailscale-user-login")
# scrypt cost: ~16 MB and a few tens of milliseconds per try.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
SALT_BYTES = 16
HASH_PREFIX = "scrypt"
LABEL_MAX = 120


def is_local(host: str, headers: Mapping[str, str], local_hosts: Iterable[str]) -> bool:
    """True for the PC's own browser; False for anything that came through a proxy."""
    if host not in set(local_hosts):
        return False
    return not any(name in headers for name in PROXY_HEADERS)


# --- PIN --------------------------------------------------------------------------------------


def pin_problem(pin: str, min_length: int) -> str | None:
    if len(pin) < min_length:
        return f"Use at least {min_length} characters."
    if len(pin) > 64:
        return "Use at most 64 characters."
    if pin != pin.strip():
        return "No spaces at the start or the end."
    return None


def _scrypt(pin: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024)


def hash_pin(pin: str) -> str:
    """``scrypt.N.r.p.<salt>.<hash>`` (base64): only characters .env accepts unquoted."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(pin, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    b64 = base64.b64encode
    return ".".join(
        [
            HASH_PREFIX,
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            b64(salt).decode(),
            b64(digest).decode(),
        ]
    )


def verify_pin(pin: str, stored: str) -> bool:
    try:
        prefix, n, r, p, salt, digest = stored.split(".")
        if prefix != HASH_PREFIX:
            return False
        expected = base64.b64decode(digest)
        actual = _scrypt(pin, base64.b64decode(salt), int(n), int(r), int(p))
    except ValueError:
        log.warning("stored PIN hash is malformed")
        return False
    return hmac.compare_digest(actual, expected)


class Lockout:
    """Counts wrong PINs; too many in a row lock remote sign-in for a while (in memory)."""

    def __init__(self, settings: RemoteSettings, clock: Clock) -> None:
        self._settings = settings
        self._clock = clock
        self._failures: list[datetime] = []
        self._lock = threading.Lock()

    def locked_until(self) -> datetime | None:
        with self._lock:
            window = timedelta(minutes=self._settings.lockout_minutes)
            now = self._clock()
            self._failures = [t for t in self._failures if now - t < window]
            if len(self._failures) < self._settings.max_attempts:
                return None
            return self._failures[-1] + window

    def begin_attempt(self) -> bool:
        """Count an attempt *before* checking the PIN; False while locked. A right PIN then
        calls succeeded(), which clears the count."""
        with self._lock:
            window = timedelta(minutes=self._settings.lockout_minutes)
            now = self._clock()
            self._failures = [t for t in self._failures if now - t < window]
            if len(self._failures) >= self._settings.max_attempts:
                return False
            self._failures.append(now)
            return True

    def failed(self) -> None:
        with self._lock:
            self._failures.append(self._clock())
        log.warning("wrong PIN for remote access", extra={"recent_failures": len(self._failures)})

    def succeeded(self) -> None:
        with self._lock:
            self._failures.clear()


# --- sessions ---------------------------------------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class SessionInfo:
    label: str
    created_at: datetime
    last_seen_at: datetime


class RemoteSessions:
    def __init__(
        self, sessions: sessionmaker[Session], settings: RemoteSettings, clock: Clock
    ) -> None:
        self._sessions = sessions
        self._settings = settings
        self._clock = clock

    def create(self, label: str) -> str:
        """A new signed-in device. Returns the cookie value (shown only once)."""
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._sessions.begin() as s:
            s.add(
                RemoteSession(
                    token_hash=_token_hash(token),
                    label=label[:LABEL_MAX],
                    created_at=now,
                    last_seen_at=now,
                )
            )
        log.info("remote device signed in", extra={"device": label[:LABEL_MAX]})
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        now = self._clock()
        with self._sessions.begin() as s:
            row = s.get(RemoteSession, _token_hash(token))
            if row is None:
                return False
            if now - row.created_at > timedelta(days=self._settings.session_days):
                s.delete(row)
                return False
            row.last_seen_at = now
            return True

    def end(self, token: str | None) -> None:
        if token:
            with self._sessions.begin() as s:
                s.execute(
                    delete(RemoteSession).where(RemoteSession.token_hash == _token_hash(token))
                )

    def end_all(self) -> int:
        with self._sessions.begin() as s:
            count = int(s.execute(delete(RemoteSession)).rowcount or 0)  # type: ignore[attr-defined]
        log.info("all remote devices signed out", extra={"count": count})
        return count

    def list(self) -> list[SessionInfo]:
        with self._sessions() as s:
            rows = s.scalars(select(RemoteSession).order_by(RemoteSession.last_seen_at.desc()))
            return [SessionInfo(r.label, r.created_at, r.last_seen_at) for r in rows]


def device_label(user_agent: str) -> str:
    """A short, human name for a device, from its browser's User-Agent."""
    ua = user_agent.lower()
    for needle, name in (
        ("iphone", "iPhone"),
        ("ipad", "iPad"),
        ("android", "Android"),
        ("macintosh", "Mac"),
        ("windows", "Windows PC"),
        ("linux", "Linux"),
    ):
        if needle in ua:
            return name
    return "Unknown device"
