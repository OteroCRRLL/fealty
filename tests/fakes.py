"""Canned Google/YouTube responses for tests."""

from __future__ import annotations

from typing import Any

import httpx
import respx

from fealty.google_auth import TOKEN_URL
from fealty.youtube import API_BASE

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


# --- Catalogs ------------------------------------------------------------------------------

PLAYLIST_ITEMS_URL = f"{API_BASE}/playlistItems"
VIDEOS_URL = f"{API_BASE}/videos"
RSS_FEED_URL = "https://www.youtube.com/feeds/videos.xml"


def video_item(
    video_id: str,
    title: str | None = None,
    published: str = "2026-11-01T10:00:00Z",
    duration: str = "PT10M30S",
    views: int | None = 1000,
    embeddable: bool = True,
    live: str = "none",
    live_details: bool = False,
    likes: int | None = None,
    comments: int | None = None,
) -> dict:
    item: dict[str, Any] = {
        "id": video_id,
        "snippet": {
            "title": title or f"Video {video_id}",
            "description": f"Description of {video_id}",
            "publishedAt": published,
            "liveBroadcastContent": live,
            "thumbnails": {"medium": {"url": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"}},
        },
        "contentDetails": {"duration": duration},
        "status": {"embeddable": embeddable},
        "statistics": {} if views is None else {"viewCount": str(views)},
    }
    if likes is not None:
        item["statistics"]["likeCount"] = str(likes)
    if comments is not None:
        item["statistics"]["commentCount"] = str(comments)
    if live_details:
        item["liveStreamingDetails"] = {"actualStartTime": published}
    return item


def mock_playlist(router: respx.Router, playlist_id: str, video_ids: list[str]) -> respx.Route:
    """Serve a playlist's items, 50 per page, linked with page tokens.

    Like YouTube, its free RSS feed shows the latest 15 (``mock_rss`` replaces it)."""
    mock_rss(router, playlist_id, video_ids[:RSS_LATEST])
    pages = [video_ids[i : i + 50] for i in range(0, len(video_ids), 50)] or [[]]

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("pageToken")
        index = int(token[1:]) if token else 0
        body: dict[str, Any] = {
            "items": [{"contentDetails": {"videoId": v}} for v in pages[index]],
            "pageInfo": {"totalResults": len(video_ids)},
        }
        if index + 1 < len(pages):
            body["nextPageToken"] = f"p{index + 1}"
        return httpx.Response(200, json=body)

    return router.get(PLAYLIST_ITEMS_URL, params__contains={"playlistId": playlist_id}).mock(
        side_effect=handler
    )


def mock_missing_playlist(router: respx.Router, playlist_id: str) -> respx.Route:
    mock_rss(router, playlist_id, httpx.Response(404))
    return router.get(PLAYLIST_ITEMS_URL, params__contains={"playlistId": playlist_id}).mock(
        return_value=api_error(404, "playlistNotFound")
    )


def mock_videos(router: respx.Router, items: list[dict]) -> respx.Route:
    """videos.list returns the requested ids that exist in ``items``."""
    by_id = {item["id"]: item for item in items}

    def handler(request: httpx.Request) -> httpx.Response:
        ids = request.url.params["id"].split(",")
        return httpx.Response(200, json={"items": [by_id[i] for i in ids if i in by_id]})

    return router.get(VIDEOS_URL).mock(side_effect=handler)


# YouTube's RSS feeds list the latest 15 videos.
RSS_LATEST = 15


def rss_feed(video_ids: list[str]) -> httpx.Response:
    entries = "".join(
        f"<entry><yt:videoId>{v}</yt:videoId><title>{v}</title></entry>" for v in video_ids
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
        'xmlns="http://www.w3.org/2005/Atom">'
        f"{entries}</feed>"
    )
    return httpx.Response(200, text=xml, headers={"content-type": "application/atom+xml"})


def mock_rss(
    router: respx.Router, playlist_id: str, response: httpx.Response | list[str]
) -> respx.Route:
    if isinstance(response, list):
        response = rss_feed(response)
    return router.get(RSS_FEED_URL, params__contains={"playlist_id": playlist_id}).mock(
        return_value=response
    )


COMMENT_THREADS_URL = f"{API_BASE}/commentThreads"
COMMENTS_URL = f"{API_BASE}/comments"


def comment(
    comment_id: str,
    text: str = "Nice video",
    author: str = "Someone",
    author_channel: str = "UCfan",
    likes: int = 0,
    published: str = "2026-11-20T10:00:00Z",
    updated: str | None = None,
) -> dict:
    return {
        "id": comment_id,
        "snippet": {
            "authorDisplayName": author,
            "authorProfileImageUrl": f"https://yt3.ggpht.com/{author_channel}",
            "authorChannelId": {"value": author_channel},
            "textOriginal": text,
            "textDisplay": text,
            "likeCount": likes,
            "publishedAt": published,
            "updatedAt": updated or published,
        },
    }


def comment_thread(top: dict, total_replies: int = 0, replies: list[dict] | None = None) -> dict:
    item: dict[str, Any] = {
        "id": top["id"],
        "snippet": {"topLevelComment": top, "totalReplyCount": total_replies},
    }
    if replies:
        item["replies"] = {"comments": replies}
    return item
