"""Canned Google/YouTube responses for tests."""

from __future__ import annotations

from typing import Any

import httpx
import respx

from mytube.google_auth import TOKEN_URL
from mytube.youtube import API_BASE

SUBSCRIPTIONS_URL = f"{API_BASE}/subscriptions"


def token_ok(
    access_token: str = "access-1", refresh_token: str | None = None, expires_in: int = 3600
) -> httpx.Response:
    body: dict[str, Any] = {
        "access_token": access_token,
        "expires_in": expires_in,
        "scope": "https://www.googleapis.com/auth/youtube.readonly",
        "token_type": "Bearer",
    }
    if refresh_token:
        body["refresh_token"] = refresh_token
    return httpx.Response(200, json=body)


def token_invalid_grant() -> httpx.Response:
    return httpx.Response(
        400,
        json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
    )


def sub_item(channel_id: str, title: str, published: str = "2024-01-02T03:04:05Z") -> dict:
    return {
        "id": f"sub-{channel_id}",
        "snippet": {
            "title": title,
            "description": f"About {title}",
            "publishedAt": published,
            "resourceId": {"kind": "youtube#channel", "channelId": channel_id},
            "thumbnails": {"default": {"url": f"https://img.example/{channel_id}.jpg"}},
        },
    }


def subscriptions_page(items: list[dict], next_token: str | None = None) -> httpx.Response:
    body: dict[str, Any] = {"items": items, "pageInfo": {"totalResults": len(items)}}
    if next_token:
        body["nextPageToken"] = next_token
    return httpx.Response(200, json=body)


def api_error(status: int, reason: str, message: str = "error") -> httpx.Response:
    return httpx.Response(
        status,
        json={"error": {"code": status, "message": message, "errors": [{"reason": reason}]}},
    )


def mock_subscriptions(router: respx.Router, pages: list[list[dict]]) -> respx.Route:
    """Serve ``pages`` in order, linked with page tokens p1, p2, ..."""
    responses = []
    for i, items in enumerate(pages):
        next_token = f"p{i + 1}" if i + 1 < len(pages) else None
        responses.append(subscriptions_page(items, next_token))
    return router.get(SUBSCRIPTIONS_URL).mock(side_effect=responses)


def mock_token(router: respx.Router, *responses: httpx.Response) -> respx.Route:
    return router.post(TOKEN_URL).mock(side_effect=list(responses))
