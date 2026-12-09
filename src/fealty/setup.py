"""First-run setup: save the Google values in .env and check each step.

The Setup page uses this so nobody has to edit .env by hand or run a command to make a key.
Values are written to .env only (never to config.toml or the database), and never shown back.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from fealty.quota import QuotaBudgetExceededError, QuotaTracker
from fealty.youtube import API_BASE

log = logging.getLogger(__name__)

ENV_CLIENT_ID = "FEALTY_GOOGLE__CLIENT_ID"
ENV_CLIENT_SECRET = "FEALTY_GOOGLE__CLIENT_SECRET"
ENV_TOKEN_KEY = "FEALTY_GOOGLE__TOKEN_KEY"
ENV_API_KEY = "FEALTY_GOOGLE__API_KEY"
ENV_TESTING_TOKEN_DAYS = "FEALTY_GOOGLE__TESTING_TOKEN_DAYS"
ENV_REMOTE_PIN_HASH = "FEALTY_REMOTE__PIN_HASH"

ENV_HEADER = (
    "# Fealty's secrets. Written by the Setup page; never share this file or commit it.\n"
    "# See .env.example for every value.\n"
)

# Where to fix things in Google Cloud (the user's own project is selected there).
API_LIBRARY_URL = "https://console.cloud.google.com/apis/library/youtube.googleapis.com"
CREDENTIALS_URL = "https://console.cloud.google.com/apis/credentials"
AUDIENCE_URL = "https://console.cloud.google.com/auth/audience"
PROJECT_CREATE_URL = "https://console.cloud.google.com/projectcreate"
AUTH_OVERVIEW_URL = "https://console.cloud.google.com/auth/overview"
BRANDING_URL = "https://console.cloud.google.com/auth/branding"
CLIENTS_URL = "https://console.cloud.google.com/auth/clients"

# "123456789012-abc...xyz.apps.googleusercontent.com"
CLIENT_ID_RE = re.compile(r"^[0-9]+-[0-9a-z]+\.apps\.googleusercontent\.com$")
# Google API keys: "AIza" + 35 characters.
API_KEY_RE = re.compile(r"^AIza[0-9A-Za-z_-]{35}$")
# One plain token: nothing that .env parsing could split, quote or treat as a comment.
_PLAIN_RE = re.compile(r"^[A-Za-z0-9_.=+/-]{1,512}$")

# Cheapest public call that needs only an API key (1 unit).
KEY_CHECK_ENDPOINT = "i18nRegions.list"
KEY_CHECK_PATH = "i18nRegions"
KEY_CHECK_COST = 1

# Reasons Google gives (error.details[].reason, or error.errors[].reason in older replies).
REASON_KEY_INVALID = "API_KEY_INVALID"
REASONS_API_DISABLED = ("SERVICE_DISABLED", "accessNotConfigured")
REASON_KEY_BLOCKED = "API_KEY_SERVICE_BLOCKED"
REASONS_QUOTA = ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded")


def client_id_problem(value: str) -> str | None:
    if not value:
        return "Paste the Client ID."
    if not CLIENT_ID_RE.fullmatch(value):
        return "That doesn't look like a Client ID: it ends in .apps.googleusercontent.com."
    return None


def client_secret_problem(value: str) -> str | None:
    if not value:
        return "Paste the Client secret."
    if not _PLAIN_RE.fullmatch(value):
        return "That doesn't look like a Client secret: copy it again, without spaces."
    return None


def api_key_problem(value: str) -> str | None:
    if not value:
        return "Paste the API key."
    if not API_KEY_RE.fullmatch(value):
        return "That doesn't look like an API key: it starts with AIza and has 39 characters."
    return None


def is_valid_token_key(value: str) -> bool:
    try:
        Fernet(value.encode())
    except ValueError:
        return False
    return True


def new_token_key() -> str:
    return Fernet.generate_key().decode()


def update_env_file(path: Path, values: Mapping[str, str | None]) -> None:
    """Set ``KEY=value`` lines in .env, keeping every other line (and comments) as they are.
    A value of None removes the key.

    Written to a temporary file first and then swapped in, so a crash can't leave half a file.
    """
    for key, value in values.items():
        if value is not None and not _PLAIN_RE.fullmatch(value):
            raise ValueError(f"unsafe value for {key}")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if not lines:
        lines = ENV_HEADER.splitlines()
    pending = dict(values)
    kept: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in values:
            value = pending.pop(key, None)
            if value is not None:
                kept.append(f"{key}={value}")
            continue  # removed, or a repeated key already written
        kept.append(line)
    lines = kept + [f"{key}={value}" for key, value in pending.items() if value is not None]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    log.info("env file updated", extra={"keys": sorted(values)})  # names only, never values


@dataclass(frozen=True)
class KeyCheck:
    ok: bool
    message: str
    fix_url: str | None = None
    # True when the key itself couldn't be judged (no quota, network): it may still be fine.
    unknown: bool = False


def _reasons(resp: httpx.Response) -> set[str]:
    try:
        err = resp.json().get("error", {})
    except ValueError:
        return set()
    found = {str(d.get("reason", "")) for d in err.get("details", []) if isinstance(d, dict)}
    found |= {str(e.get("reason", "")) for e in err.get("errors", []) if isinstance(e, dict)}
    return found - {""}


def check_api_key(http: httpx.Client, quota: QuotaTracker, key: str) -> KeyCheck:
    """Try the key with one cheap YouTube call (1 unit) and say what is wrong, if anything."""
    try:
        quota.check(KEY_CHECK_COST)
    except QuotaBudgetExceededError:
        return KeyCheck(False, "No API quota left today to test the key.", unknown=True)
    try:
        resp = http.get(
            f"{API_BASE}/{KEY_CHECK_PATH}",
            params={"part": "snippet", "hl": "en"},
            # In a header, not the URL, so the key never shows up in logs.
            headers={"X-Goog-Api-Key": key},
        )
    except httpx.HTTPError as exc:
        log.warning("api key check failed", extra={"error": str(exc)})
        return KeyCheck(False, "Couldn't reach Google to test the key.", unknown=True)
    finally:
        quota.record(KEY_CHECK_ENDPOINT, KEY_CHECK_COST)
    log.info("api key check", extra={"status": resp.status_code})
    if resp.status_code == httpx.codes.OK:
        return KeyCheck(True, "The key works.")
    reasons = _reasons(resp)
    if REASON_KEY_INVALID in reasons:
        return KeyCheck(False, "Google says the key is not valid: copy it again.", CREDENTIALS_URL)
    if reasons & set(REASONS_API_DISABLED):
        return KeyCheck(
            False,
            "YouTube Data API v3 is not enabled in the key's project: enable it, then try again.",
            API_LIBRARY_URL,
        )
    if REASON_KEY_BLOCKED in reasons:
        return KeyCheck(
            False,
            "The key's restrictions don't allow YouTube Data API v3: add it to the key's API "
            "restrictions.",
            CREDENTIALS_URL,
        )
    if reasons & set(REASONS_QUOTA):
        return KeyCheck(False, "Google's daily quota is used up: try again tomorrow.", unknown=True)
    return KeyCheck(False, f"Google refused the key (HTTP {resp.status_code}).", CREDENTIALS_URL)


def api_disabled_in(summary: str | None) -> bool:
    """Did a sync fail because YouTube Data API v3 isn't enabled in the OAuth project?"""
    return bool(summary) and any(r in summary for r in REASONS_API_DISABLED)  # type: ignore[operator]
