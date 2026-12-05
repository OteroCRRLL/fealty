"""Channel catalogs: list long-form uploads, fetch video details, detect new uploads via RSS."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from fealty.models import Channel, Subscription, Video
from fealty.timeparse import parse_api_time
from fealty.youtube import MAX_RESULTS, YouTubeApiError, YouTubeClient

log = logging.getLogger(__name__)

# Unofficial per-channel playlist with long-form uploads only (no Shorts, no lives).
# Verified in docs/spikes.md (spike 1).
LONG_FORM_PLAYLIST_PREFIX = "UULF"
RSS_URL = "https://www.youtube.com/feeds/videos.xml"
RSS_NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
# The RSS feed lists at most this many latest items.
RSS_MAX_ITEMS = 15

VIDEO_PARTS = "snippet,contentDetails,statistics,status,liveStreamingDetails"

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def long_form_playlist_id(channel_id: str) -> str:
    """'UCabc…' -> 'UULFabc…'."""
    if not channel_id.startswith("UC"):
        raise ValueError(f"Unexpected channel id: {channel_id}")
    return LONG_FORM_PLAYLIST_PREFIX + channel_id[2:]


def parse_duration(value: str | None) -> int | None:
    """ISO 8601 duration ('PT1H2M3S', 'P1DT2H') -> seconds. None if missing or unparsable."""
    if not value:
        return None
    match = _DURATION_RE.match(value)
    if not match:
        return None
    parts = {k: int(v) for k, v in match.groupdict().items() if v}
    return (
        parts.get("days", 0) * 86400
        + parts.get("hours", 0) * 3600
        + parts.get("minutes", 0) * 60
        + parts.get("seconds", 0)
    )


@dataclass(frozen=True)
class VideoDetails:
    id: str
    title: str
    description: str
    published_at: datetime
    duration_seconds: int | None
    thumbnail_url: str | None
    view_count: int | None
    embeddable: bool
    live_content: str
    had_live_details: bool
    like_count: int | None = None
    comment_count: int | None = None


def _best_thumbnail(thumbnails: dict[str, Any]) -> str | None:
    for size in ("medium", "high", "standard", "default"):
        url = thumbnails.get(size, {}).get("url")
        if url:
            return url
    return None


@dataclass(frozen=True)
class VideoStats:
    views: int | None
    likes: int | None  # None when the creator hides it
    comments: int | None  # None when comments are turned off


def parse_statistics(item: dict[str, Any]) -> VideoStats:
    stats = item.get("statistics", {})

    def number(key: str) -> int | None:
        value = stats.get(key)
        return int(value) if value is not None else None

    return VideoStats(number("viewCount"), number("likeCount"), number("commentCount"))


def parse_video(item: dict[str, Any]) -> VideoDetails | None:
    snippet = item.get("snippet", {})
    published = parse_api_time(snippet.get("publishedAt"))
    if not item.get("id") or published is None:
        log.warning("video without id or publish date", extra={"video_id": item.get("id")})
        return None
    stats = parse_statistics(item)
    return VideoDetails(
        id=item["id"],
        title=snippet.get("title", ""),
        description=snippet.get("description", ""),
        published_at=published,
        duration_seconds=parse_duration(item.get("contentDetails", {}).get("duration")),
        thumbnail_url=_best_thumbnail(snippet.get("thumbnails", {})),
        view_count=stats.views,
        embeddable=bool(item.get("status", {}).get("embeddable", True)),
        live_content=snippet.get("liveBroadcastContent", "none"),
        had_live_details="liveStreamingDetails" in item,
        like_count=stats.likes,
        comment_count=stats.comments,
    )


def list_playlist_video_ids(
    yt: YouTubeClient,
    playlist_id: str,
    stop_at: set[str] | None = None,
    limit: int | None = None,
) -> list[str]:
    """Video ids of a playlist, newest first.

    Stops early at the first id in ``stop_at``, or after ``limit`` ids (without requesting
    more pages). A missing playlist (channel without long-form videos) is an empty list.
    """
    ids: list[str] = []
    try:
        for item in yt.paginate(
            "playlistItems.list", {"part": "contentDetails", "playlistId": playlist_id}
        ):
            video_id = item.get("contentDetails", {}).get("videoId")
            if not video_id:
                continue
            if stop_at and video_id in stop_at:
                break
            ids.append(video_id)
            if limit is not None and len(ids) >= limit:
                break
    except YouTubeApiError as exc:
        if exc.status == 404:
            log.info("playlist not found (no long-form videos)", extra={"playlist": playlist_id})
            return []
        raise
    return ids


def fetch_video_details(yt: YouTubeClient, video_ids: Iterable[str]) -> dict[str, VideoDetails]:
    """Details for the given ids, in batches of 50 (1 unit each). Missing ids are omitted."""
    ids = list(dict.fromkeys(video_ids))
    found: dict[str, VideoDetails] = {}
    for start in range(0, len(ids), MAX_RESULTS):
        batch = ids[start : start + MAX_RESULTS]
        body = yt.get("videos.list", {"part": VIDEO_PARTS, "id": ",".join(batch)})
        for item in body.get("items", []):
            video = parse_video(item)
            if video is not None:
                found[video.id] = video
    return found


def upsert_videos(
    session: Session, channel_id: str, videos: Iterable[VideoDetails], now: datetime
) -> int:
    """Insert or update videos. Returns how many were new."""
    new = 0
    for v in videos:
        row = session.get(Video, v.id)
        if row is None:
            row = Video(
                id=v.id, channel_id=channel_id, first_seen_at=now, published_at=v.published_at
            )
            session.add(row)
            new += 1
        row.channel_id = channel_id
        row.title = v.title
        row.description = v.description
        row.published_at = v.published_at
        row.duration_seconds = v.duration_seconds
        row.thumbnail_url = v.thumbnail_url
        row.view_count = v.view_count
        row.like_count = v.like_count
        row.comment_count = v.comment_count
        row.embeddable = v.embeddable
        row.live_content = v.live_content
        row.had_live_details = v.had_live_details
        row.available = True
        row.updated_at = now
        row.refreshed_at = now
    return new


def store_unavailable(
    session: Session, channel_id: str, video_ids: Iterable[str], now: datetime
) -> None:
    """Record ids listed in the playlist that YouTube didn't return (private or deleted).

    Stored as unavailable placeholders, so later checks don't pay to look them up again.
    """
    for video_id in video_ids:
        row = session.get(Video, video_id)
        if row is None:
            session.add(
                Video(
                    id=video_id,
                    channel_id=channel_id,
                    title="",
                    published_at=now,
                    available=False,
                    first_seen_at=now,
                    updated_at=now,
                    refreshed_at=now,
                )
            )
        else:
            row.available = False
            row.updated_at = now
            row.refreshed_at = now


class RssClient:
    """Reads YouTube's free RSS feeds (no API key, no quota)."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def playlist_video_ids(self, playlist_id: str) -> list[str]:
        """Latest (up to 15) video ids, newest first. A missing playlist is an empty list."""
        resp = self._http.get(RSS_URL, params={"playlist_id": playlist_id})
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        ids = [
            entry.findtext("yt:videoId", namespaces=RSS_NS) or ""
            for entry in root.findall("atom:entry", RSS_NS)
        ]
        return [i for i in ids if i]


@dataclass(frozen=True)
class ChannelStats:
    channel_id: str
    title: str
    thumbnail_url: str | None
    videos: int
    latest_video_at: datetime | None
    uploads_per_month: float
    catalog_synced_at: datetime | None


# Upload rhythm is measured over this window.
RHYTHM_WINDOW_DAYS = 365


def channel_stats(session: Session, user_id: int, now: datetime) -> list[ChannelStats]:
    """Per subscribed channel: feed-eligible videos, latest upload and upload rhythm."""
    eligible = Video.available.is_(True) & (Video.live_content == "none")
    window_start = now - timedelta(days=RHYTHM_WINDOW_DAYS)
    rows = session.execute(
        select(
            Channel.id,
            Channel.title,
            Channel.thumbnail_url,
            Channel.catalog_synced_at,
            func.count(Video.id).filter(eligible),
            func.max(case((eligible, Video.published_at))),
            func.count(Video.id).filter(eligible & (Video.published_at >= window_start)),
        )
        .join(Subscription, Subscription.channel_id == Channel.id)
        .outerjoin(Video, Video.channel_id == Channel.id)
        .where(Subscription.user_id == user_id, Subscription.active.is_(True))
        .group_by(Channel.id)
    ).all()
    stats = [
        ChannelStats(
            channel_id=cid,
            title=title,
            thumbnail_url=thumb,
            videos=videos,
            latest_video_at=latest,
            uploads_per_month=round(recent / 12, 1),
            catalog_synced_at=synced,
        )
        for cid, title, thumb, synced, videos, latest, recent in rows
    ]
    stats.sort(key=lambda s: s.title.casefold())
    return stats
