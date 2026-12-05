"""Keep data read from YouTube within YouTube's limits.

YouTube's developer policies (https://developers.google.com/youtube/terms/developer-policies):

- III.E.4: public data (titles, descriptions, pictures, counts) may be kept at most 30 days;
  after that it must be refreshed or deleted. There is no exception for personal use.
- III.D.2: when the user disconnects in the app, account data must be deleted within 7 days;
  when access is revoked from Google's settings, within 30 days.

So:

- ``refresh`` re-reads the oldest videos and channels (an even share each run, so the cost is
  spread out). What YouTube no longer returns is deleted.
- ``purge_expired`` deletes what couldn't be refreshed in time (no connection, no quota). It
  needs no network and runs even when disconnected.
- ``forget_account_data`` deletes the subscription list (on disconnect).

"Deleting" a video keeps only its id, and only when the user's own records point at it (watched,
hidden, watch later, playback position), so that history survives. Everything YouTube said
about it is wiped. A video with no such record is deleted entirely.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import VIDEO_PARTS, parse_video, upsert_videos
from fealty.clock import Clock
from fealty.config import RetentionSettings
from fealty.models import (
    DEFAULT_USER_ID,
    Channel,
    ChannelLink,
    ChannelPref,
    HandleLookup,
    Subscription,
    SyncRun,
    Video,
    VideoState,
)
from fealty.youtube import MAX_RESULTS, YouTubeClient

log = logging.getLogger(__name__)

KIND_SUBSCRIPTIONS = "subscriptions"  # same value as sync.KIND_SUBSCRIPTIONS (no import cycle)
# Stands in for the publish date of a video whose details were deleted (the column is required).
FORGOTTEN_DATE = datetime(1970, 1, 1)


@dataclass(frozen=True)
class RefreshResult:
    videos: int = 0
    videos_gone: int = 0
    channels: int = 0
    channels_gone: int = 0
    units: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.videos} videos refreshed ({self.videos_gone} gone), "
            f"{self.channels} channels ({self.channels_gone} gone), "
            f"{self.units} units, {self.seconds:.1f}s"
        )


@dataclass(frozen=True)
class PurgeResult:
    videos_deleted: int = 0
    videos_kept_as_id: int = 0
    channels: int = 0
    subscriptions: int = 0
    links: int = 0
    handles: int = 0

    @property
    def anything(self) -> bool:
        return any(
            (
                self.videos_deleted,
                self.videos_kept_as_id,
                self.channels,
                self.subscriptions,
                self.links,
                self.handles,
            )
        )


# --- deleting ----------------------------------------------------------------------------


def forget_videos(session: Session, video_ids: Iterable[str]) -> tuple[int, int]:
    """Delete what YouTube said about these videos. Returns (deleted, kept as a bare id)."""
    ids = list(dict.fromkeys(video_ids))
    if not ids:
        return 0, 0
    kept: set[str] = set()
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        kept |= set(
            session.scalars(select(VideoState.video_id).where(VideoState.video_id.in_(batch)))
        )
    gone = [i for i in ids if i not in kept]
    for start in range(0, len(gone), 500):
        session.execute(delete(Video).where(Video.id.in_(gone[start : start + 500])))
    if kept:
        session.execute(
            update(Video)
            .where(Video.id.in_(kept))
            .values(
                title="",
                description="",
                published_at=FORGOTTEN_DATE,
                duration_seconds=None,
                thumbnail_url=None,
                view_count=None,
                like_count=None,
                comment_count=None,
                live_content="none",
                had_live_details=False,
                available=False,
                refreshed_at=None,
            )
        )
    return len(gone), len(kept)


def forget_channel(session: Session, channel_id: str, *, closed: bool) -> None:
    """Delete what YouTube said about a channel. ``closed``: YouTube no longer has it, so its
    videos go too; otherwise they are kept (each video has its own time limit)."""
    if closed:
        forget_videos(
            session, session.scalars(select(Video.id).where(Video.channel_id == channel_id))
        )
    still_used = (
        session.scalar(select(func.count()).where(Video.channel_id == channel_id))
        or session.get(ChannelPref, (DEFAULT_USER_ID, channel_id)) is not None
    )
    if not still_used:
        session.execute(delete(Channel).where(Channel.id == channel_id))
        return
    # Kept as a bare id: the user's records (a starred channel, watched videos) point at it.
    channel = session.get(Channel, channel_id)
    if channel is not None:
        channel.title = ""
        channel.description = ""
        channel.thumbnail_url = None
        channel.refreshed_at = None
        channel.catalog_synced_at = None
        channel.rss_checked_at = None
        channel.featured_checked_at = None
        channel.guest_videos_at = None


def forget_account_data(session: Session, user_id: int = DEFAULT_USER_ID) -> int:
    """Delete the subscription list read from the user's account. Returns rows deleted."""
    result = session.execute(delete(Subscription).where(Subscription.user_id == user_id))
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def purge_expired(
    sessions: sessionmaker[Session], settings: RetentionSettings, now: datetime
) -> PurgeResult:
    """Delete what hasn't been refreshed within ``max_age_days``. No network, no quota."""
    cutoff = now - timedelta(days=settings.max_age_days)
    with sessions.begin() as s:
        expired = list(
            s.execute(
                select(Video.id, Video.channel_id, Video.available).where(
                    Video.refreshed_at < cutoff
                )
            )
        )
        deleted, kept = forget_videos(s, (vid for vid, _, _ in expired))
        # Their channels lost (part of) their catalog: download it again once possible.
        # (Not for unavailable placeholders: a bare id, nothing to download.)
        touched = {cid for _, cid, available in expired if available}
        if touched:
            s.execute(
                update(Channel)
                .where(Channel.id.in_(touched))
                .values(catalog_synced_at=None, guest_videos_at=None)
            )
        channels = list(s.scalars(select(Channel.id).where(Channel.refreshed_at < cutoff)))
        for channel_id in channels:
            forget_channel(s, channel_id, closed=False)
        # The subscription list is account data: gone if not read again within the limit.
        last_ok = s.scalar(
            select(func.max(SyncRun.finished_at)).where(
                SyncRun.kind == KIND_SUBSCRIPTIONS, SyncRun.status == "ok"
            )
        )
        subscriptions = 0
        if last_ok is None or last_ok < cutoff:
            subscriptions = int(
                s.execute(delete(Subscription).where(Subscription.first_seen_at < cutoff)).rowcount  # type: ignore[attr-defined]
                or 0
            )
        links = int(
            s.execute(delete(ChannelLink).where(ChannelLink.updated_at < cutoff)).rowcount  # type: ignore[attr-defined]
            or 0
        )
        handles = int(
            s.execute(delete(HandleLookup).where(HandleLookup.looked_up_at < cutoff)).rowcount  # type: ignore[attr-defined]
            or 0
        )
    result = PurgeResult(deleted, kept, len(channels), subscriptions, links, handles)
    if result.anything:
        log.info("expired youtube data deleted", extra=result.__dict__)
    return result


# --- refreshing --------------------------------------------------------------------------


def videos_due(session: Session, settings: RetentionSettings, now: datetime) -> list[str]:
    """Oldest videos first: those past ``refresh_after_days``, and at least an even share of
    the catalog, so that over time each run refreshes about the same number."""
    # Unavailable placeholders too: they may come back (a private video made public).
    refreshable = Video.refreshed_at.is_not(None)
    total = session.scalar(select(func.count()).where(refreshable)) or 0
    if not total:
        return []
    overdue = (
        session.scalar(
            select(func.count()).where(
                refreshable,
                Video.refreshed_at < now - timedelta(days=settings.refresh_after_days),
            )
        )
        or 0
    )
    runs_per_cycle = settings.refresh_after_days * 24 / settings.refresh_interval_hours
    share = math.ceil(total / runs_per_cycle)
    limit = min(max(share, overdue), settings.refresh_max_units * MAX_RESULTS)
    return list(
        session.scalars(
            select(Video.id).where(refreshable).order_by(Video.refreshed_at).limit(limit)
        )
    )


def _refresh_videos(
    yt: YouTubeClient, sessions: sessionmaker[Session], ids: list[str], now: datetime
) -> tuple[int, int]:
    refreshed = gone = 0
    for start in range(0, len(ids), MAX_RESULTS):
        batch = ids[start : start + MAX_RESULTS]
        body = yt.get("videos.list", {"part": VIDEO_PARTS, "id": ",".join(batch)})
        items = body.get("items", [])
        returned = {str(item.get("id")) for item in items}
        with sessions.begin() as s:
            channel_of = {
                vid: cid
                for vid, cid in s.execute(
                    select(Video.id, Video.channel_id).where(Video.id.in_(batch))
                )
            }
            by_channel: dict[str, list] = {}
            for item in items:
                video = parse_video(item)
                if video is not None and video.id in channel_of:
                    by_channel.setdefault(channel_of[video.id], []).append(video)
            for channel_id, videos in by_channel.items():
                refreshed += len(videos)
                upsert_videos(s, channel_id, videos, now)
            # Only what a successful reply left out: deleted or made private on YouTube.
            missing = [vid for vid in batch if vid not in returned]
            placeholders = set(
                s.scalars(select(Video.id).where(Video.id.in_(missing), Video.available.is_(False)))
            )
            # Already known as unavailable: a bare id, checked again. Keeping it saves paying
            # to look it up whenever it shows in the channel's RSS feed.
            if placeholders:
                s.execute(update(Video).where(Video.id.in_(placeholders)).values(refreshed_at=now))
            gone += sum(forget_videos(s, [v for v in missing if v not in placeholders]))
    return refreshed, gone


def _refresh_channels(
    yt: YouTubeClient, sessions: sessionmaker[Session], settings: RetentionSettings, now: datetime
) -> tuple[int, int]:
    stale = now - timedelta(days=settings.refresh_after_days)
    with sessions() as s:
        ids = list(
            s.scalars(
                select(Channel.id)
                .where(Channel.refreshed_at < stale)
                .order_by(Channel.refreshed_at)
                .limit(settings.refresh_max_units * MAX_RESULTS)
            )
        )
    refreshed = gone = 0
    for start in range(0, len(ids), MAX_RESULTS):
        batch = ids[start : start + MAX_RESULTS]
        body = yt.get("channels.list", {"part": "snippet", "id": ",".join(batch)})
        items = {str(item.get("id")): item for item in body.get("items", [])}
        with sessions.begin() as s:
            for channel_id in batch:
                item = items.get(channel_id)
                channel = s.get(Channel, channel_id)
                if channel is None:
                    continue
                if item is None:  # closed or terminated
                    forget_channel(s, channel_id, closed=True)
                    gone += 1
                    continue
                snippet = item.get("snippet", {})
                thumbs = snippet.get("thumbnails", {})
                best = thumbs.get("high") or thumbs.get("medium") or thumbs.get("default")
                channel.title = snippet.get("title", channel.title)
                channel.description = snippet.get("description", "")
                channel.thumbnail_url = best.get("url") if best else None
                channel.refreshed_at = now
                refreshed += 1
    return refreshed, gone


def refresh(
    yt: YouTubeClient,
    sessions: sessionmaker[Session],
    settings: RetentionSettings,
    clock: Clock,
) -> RefreshResult:
    """Re-read the oldest videos and channels from YouTube (about 1 unit per 50)."""
    start = time.perf_counter()
    now = clock()
    with sessions() as s:
        ids = videos_due(s, settings, now)
    videos, videos_gone = _refresh_videos(yt, sessions, ids, now)
    channels, channels_gone = _refresh_channels(yt, sessions, settings, now)
    return RefreshResult(
        videos=videos,
        videos_gone=videos_gone,
        channels=channels,
        channels_gone=channels_gone,
        seconds=round(time.perf_counter() - start, 2),
    )
