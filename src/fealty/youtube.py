"""Thin YouTube Data API v3 client. Every call is quota-checked, metered and logged."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from typing import Any

import httpx

from fealty.google_auth import Credentials
from fealty.quota import QuotaTracker

log = logging.getLogger(__name__)

API_BASE = "https://www.googleapis.com/youtube/v3"
MAX_RESULTS = 50  # API maximum per page.

# Quota cost per call, from Google's quota calculator.
ENDPOINT_COSTS: dict[str, int] = {
    "subscriptions.list": 1,
    "channels.list": 1,
    "playlistItems.list": 1,
    "videos.list": 1,
    "channelSections.list": 1,
    "commentThreads.list": 1,
    "comments.list": 1,
}

# Public data read with the API key instead of the login: Google wants a much wider
# permission (edit and delete) to read comments through the login.
KEY_ENDPOINTS = frozenset({"commentThreads.list", "comments.list"})
# Only these need the login (your own subscriptions). With Fealty's shared project and an API key
# of your own, everything else (public data) goes through your key, on your project's quota.
LOGIN_ENDPOINTS = frozenset({"subscriptions.list"})
REASON_NO_API_KEY = "noApiKey"

_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}
# The project's quota for the day is used up (not just too many calls per minute).
_DAILY_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}


class YouTubeApiError(RuntimeError):
    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(f"YouTube API {status} {reason}: {message}")
        self.status = status
        self.reason = reason


class QuotaExhaustedError(YouTubeApiError):
    """Google itself refused the call for quota reasons."""


class YouTubeClient:
    def __init__(
        self,
        http: httpx.Client,
        credentials: Credentials,
        quota: QuotaTracker,
        api_key: str = "",
        key_for_public_data: bool = False,
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._key_for_public_data = key_for_public_data
        self._credentials = credentials
        self._quota = quota
        self.units_spent = 0  # Since this client was created; used to cost sync runs.

    @property
    def quota(self) -> QuotaTracker:
        return self._quota

    def set_api_key(self, api_key: str) -> None:
        """Use a new API key from now on (saved on the Setup page)."""
        self._api_key = api_key

    def get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        """Call ``GET /<resource>`` for an endpoint name like ``subscriptions.list``."""
        cost = ENDPOINT_COSTS[endpoint]
        if endpoint in KEY_ENDPOINTS and not self._api_key:
            raise YouTubeApiError(0, REASON_NO_API_KEY, f"{endpoint} needs FEALTY_GOOGLE__API_KEY")
        path = endpoint.split(".")[0]
        resp = self._call(endpoint, path, params, cost, force_refresh=False)
        if resp.status_code == 401:
            # Access token rejected: refresh once and retry.
            resp = self._call(endpoint, path, params, cost, force_refresh=True)
        if resp.status_code != 200:
            reason, message = _parse_error(resp)
            if resp.status_code == 403 and reason in _QUOTA_REASONS:
                if reason in _DAILY_QUOTA_REASONS:
                    self._quota.pause_until_reset()
                raise QuotaExhaustedError(resp.status_code, reason, message)
            raise YouTubeApiError(resp.status_code, reason, message)
        return resp.json()

    def paginate(self, endpoint: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield every item across all pages."""
        page_token: str | None = None
        while True:
            page_params = {**params, "maxResults": MAX_RESULTS}
            if page_token:
                page_params["pageToken"] = page_token
            body = self.get(endpoint, page_params)
            yield from body.get("items", [])
            page_token = body.get("nextPageToken")
            if not page_token:
                return

    def _call(
        self, endpoint: str, path: str, params: dict[str, Any], cost: int, *, force_refresh: bool
    ) -> httpx.Response:
        self._quota.check(cost)
        use_key = endpoint in KEY_ENDPOINTS or (
            self._key_for_public_data and self._api_key and endpoint not in LOGIN_ENDPOINTS
        )
        if use_key:
            # In a header, not the URL, so the key never shows up in logs.
            headers = {"X-Goog-Api-Key": self._api_key}
        else:
            token = self._credentials.access_token(force_refresh=force_refresh)
            headers = {"Authorization": f"Bearer {token}"}
        start = time.perf_counter()
        try:
            resp = self._http.get(f"{API_BASE}/{path}", params=params, headers=headers)
        finally:
            # Google charges failed requests too, so always record the cost.
            self._quota.record(endpoint, cost)
            self.units_spent += cost
        log.info(
            "youtube api call",
            extra={
                "endpoint": endpoint,
                "status": resp.status_code,
                "units": cost,
                "page": bool(params.get("pageToken")),
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )
        return resp


def _parse_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        err = resp.json().get("error", {})
    except ValueError:
        return "http_error", resp.text[:200]
    errors = err.get("errors") or [{}]
    return str(errors[0].get("reason", "unknown")), str(err.get("message", ""))
