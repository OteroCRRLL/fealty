"""Comments and live statistics of a video, read-only.

Comments are fetched when a video is opened and never stored: they are always current and
nothing has to be refreshed or deleted later (YouTube's policy on stored API data).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from mytube.catalog import VideoStats, parse_api_time, parse_statistics
from mytube.clock import Clock
from mytube.config import CommentSettings
from mytube.models import Video
from mytube.youtube import YouTubeClient

log = logging.getLogger(__name__)

ORDER_TOP = "relevance"
ORDER_NEWEST = "time"
ORDERS = (ORDER_TOP, ORDER_NEWEST)
# Google's reason when the creator turned comments off.
REASON_DISABLED = "commentsDisabled"


@dataclass(frozen=True)
class Comment:
    id: str
    author: str
    author_avatar: str | None
    author_channel_id: str | None
    text: str
    likes: int
    published_at: datetime | None
    edited: bool
    by_creator: bool  # written by the video's own channel


@dataclass(frozen=True)
class Thread:
    comment: Comment
    reply_count: int
    # The few replies YouTube sends along with the thread (up to 5); the rest on demand.
    replies: list[Comment]


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    next_page: str | None


def _comment(item: dict[str, Any], creator_id: str | None) -> Comment:
    s = item.get("snippet", {})
    author_id = s.get("authorChannelId", {}).get("value")
    published = s.get("publishedAt")
    return Comment(
        id=item.get("id", ""),
        author=s.get("authorDisplayName", ""),
        author_avatar=s.get("authorProfileImageUrl"),
        author_channel_id=author_id,
        text=s.get("textOriginal") or s.get("textDisplay", ""),
        likes=int(s.get("likeCount", 0)),
        published_at=parse_api_time(published),
        edited=bool(published and s.get("updatedAt") and s["updatedAt"] != published),
        by_creator=bool(creator_id and author_id == creator_id),
    )


class CommentService:
    def __init__(
        self,
        yt: YouTubeClient,
        sessions: sessionmaker[Session],
        settings: CommentSettings,
        clock: Clock,
    ) -> None:
        self._yt = yt
        self._sessions = sessions
        self._settings = settings
        self._clock = clock

    def threads(
        self, video_id: str, channel_id: str | None, order: str, page: str | None
    ) -> Page[Thread]:
        """One page of top-level comments with their first replies (1 API unit)."""
        params: dict[str, Any] = {
            "part": "snippet,replies",
            "videoId": video_id,
            "order": order if order in ORDERS else ORDER_TOP,
            "maxResults": self._settings.page_size,
            "textFormat": "plainText",
        }
        if page:
            params["pageToken"] = page
        body = self._yt.get("commentThreads.list", params)
        threads = []
        for item in body.get("items", []):
            snippet = item.get("snippet", {})
            top = snippet.get("topLevelComment", {})
            replies = [_comment(r, channel_id) for r in item.get("replies", {}).get("comments", [])]
            replies.sort(key=lambda c: c.published_at or datetime.min)  # oldest first, like YouTube
            threads.append(
                Thread(_comment(top, channel_id), int(snippet.get("totalReplyCount", 0)), replies)
            )
        return Page(threads, body.get("nextPageToken"))

    def replies(self, parent_id: str, channel_id: str | None, page: str | None) -> Page[Comment]:
        """One page of replies to a comment (1 API unit)."""
        params: dict[str, Any] = {
            "part": "snippet",
            "parentId": parent_id,
            "maxResults": self._settings.page_size,
            "textFormat": "plainText",
        }
        if page:
            params["pageToken"] = page
        body = self._yt.get("comments.list", params)
        items = [_comment(c, channel_id) for c in body.get("items", [])]
        return Page(items, body.get("nextPageToken"))

    def refresh_stats(self, video_id: str) -> VideoStats | None:
        """Current views, likes and comment count (1 API unit), saved on the video."""
        body = self._yt.get("videos.list", {"part": "statistics", "id": video_id})
        items = body.get("items", [])
        if not items:
            return None
        stats = parse_statistics(items[0])
        with self._sessions.begin() as s:
            row = s.get(Video, video_id)
            if row is not None:
                if stats.views is not None:
                    row.view_count = stats.views
                row.like_count = stats.likes
                row.comment_count = stats.comments
                row.updated_at = self._clock()
        return stats
