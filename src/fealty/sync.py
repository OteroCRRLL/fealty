"""Sync jobs: bring local data in line with YouTube."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any, TypeVar

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import (
    RSS_MAX_ITEMS,
    RssClient,
    fetch_video_details,
    list_playlist_video_ids,
    long_form_playlist_id,
    store_unavailable,
    upsert_videos,
)
from fealty.clock import Clock, utcnow
from fealty.config import RetentionSettings, SyncSettings
from fealty.google_auth import NotConnectedError
from fealty.guests import GuestService, GuestSyncResult
from fealty.models import DEFAULT_USER_ID, Channel, Subscription, SyncRun, Video
from fealty.retention import RefreshResult, purge_expired, refresh
from fealty.timeparse import parse_api_time
from fealty.youtube import MAX_RESULTS, QuotaExhaustedError, YouTubeApiError, YouTubeClient

log = logging.getLogger(__name__)

KIND_SUBSCRIPTIONS = "subscriptions"
KIND_CATALOG = "catalog"
KIND_RSS = "rss"
KIND_GUESTS = "guests"
KIND_REFRESH = "refresh"

MODE_RECENT = "recent"
MODE_FULL = "full"
MODE_CATCH_UP = "catch_up"
MODE_RSS = "rss"


@dataclass(frozen=True)
class RemoteSubscription:
    channel_id: str
    title: str
    description: str
    thumbnail_url: str | None
    subscribed_at: datetime | None


@dataclass(frozen=True)
class SubscriptionSyncResult:
    total: int
    added: int
    removed: int
    units: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.total} channels (+{self.added} / -{self.removed}), "
            f"{self.units} units, {self.seconds:.1f}s"
        )


@dataclass(frozen=True)
class CatalogSyncResult:
    channels: int = 0
    videos_new: int = 0
    unavailable: int = 0
    # Stopped to keep the quota reserve; it goes on another day.
    paused: bool = False
    units: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        paused = ", paused to keep the daily quota reserve" if self.paused else ""
        return (
            f"{self.channels} channels, {self.videos_new} videos "
            f"({self.unavailable} unavailable){paused}, {self.units} units, {self.seconds:.1f}s"
        )


@dataclass(frozen=True)
class RssSyncResult:
    channels: int = 0
    videos_new: int = 0
    catch_ups: int = 0
    failures: int = 0
    units: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.channels} channels checked, {self.videos_new} new videos, "
            f"{self.catch_ups} catch-ups, {self.failures} failures, "
            f"{self.units} units, {self.seconds:.1f}s"
        )


R = TypeVar("R", SubscriptionSyncResult, CatalogSyncResult, RssSyncResult, GuestSyncResult)


class SyncAlreadyRunningError(RuntimeError):
    pass


def _best_thumbnail(thumbnails: dict[str, Any]) -> str | None:
    for size in ("medium", "high", "default"):
        url = thumbnails.get(size, {}).get("url")
        if url:
            return url
    return None


def fetch_subscriptions(yt: YouTubeClient) -> list[RemoteSubscription]:
    subs: dict[str, RemoteSubscription] = {}
    for item in yt.paginate("subscriptions.list", {"part": "snippet", "mine": "true"}):
        snippet = item.get("snippet", {})
        channel_id = snippet.get("resourceId", {}).get("channelId")
        if not channel_id:
            log.warning("subscription without channel id", extra={"item_id": item.get("id")})
            continue
        subs[channel_id] = RemoteSubscription(
            channel_id=channel_id,
            title=snippet.get("title", ""),
            description=snippet.get("description", ""),
            thumbnail_url=_best_thumbnail(snippet.get("thumbnails", {})),
            subscribed_at=parse_api_time(snippet.get("publishedAt")),
        )
    return list(subs.values())


def apply_subscriptions(
    session: Session,
    remote: list[RemoteSubscription],
    now: datetime,
    user_id: int = DEFAULT_USER_ID,
) -> tuple[int, int]:
    """Make the local subscription list match ``remote``. Returns (added, removed)."""
    remote_by_id = {r.channel_id: r for r in remote}
    existing = {
        sub.channel_id: sub
        for sub in session.scalars(select(Subscription).where(Subscription.user_id == user_id))
    }
    added = removed = 0

    for channel_id, r in remote_by_id.items():
        channel = session.get(Channel, channel_id)
        if channel is None:
            channel = Channel(id=channel_id, title=r.title, first_seen_at=now)
            session.add(channel)
        channel.title = r.title
        channel.description = r.description
        channel.thumbnail_url = r.thumbnail_url
        channel.updated_at = now
        channel.refreshed_at = now

        sub = existing.get(channel_id)
        if sub is None:
            session.add(
                Subscription(
                    user_id=user_id,
                    channel_id=channel_id,
                    active=True,
                    subscribed_at=r.subscribed_at,
                    first_seen_at=now,
                )
            )
            added += 1
        elif not sub.active:
            sub.active = True
            sub.unsubscribed_at = None
            sub.subscribed_at = r.subscribed_at
            added += 1

    for channel_id, sub in existing.items():
        if sub.active and channel_id not in remote_by_id:
            sub.active = False
            sub.unsubscribed_at = now
            removed += 1
    return added, removed


class SyncService:
    """Runs sync jobs, one at a time, and records each run in ``sync_run``."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        youtube: YouTubeClient,
        rss: RssClient,
        settings: SyncSettings,
        clock: Clock = utcnow,
        guests: GuestService | None = None,
        retention: RetentionSettings | None = None,
    ) -> None:
        self._sessions = session_factory
        self._retention = retention or RetentionSettings()
        self._guests = guests
        self._yt = youtube
        self._rss = rss
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()

    # --- public jobs ---------------------------------------------------------------------

    def sync_subscriptions(self, trigger: str) -> SubscriptionSyncResult:
        return self._job(KIND_SUBSCRIPTIONS, trigger, self._subscriptions)

    def sync_catalogs(self, trigger: str) -> CatalogSyncResult:
        """Download the full catalog of every subscribed channel that doesn't have one yet."""
        return self._job(KIND_CATALOG, trigger, self._catalogs)

    def check_new_uploads(self, trigger: str) -> RssSyncResult:
        """Look for new uploads of every synced channel through the free RSS feeds."""
        return self._job(KIND_RSS, trigger, self._new_uploads)

    def discover_guests(self, trigger: str) -> GuestSyncResult:
        """Refresh guest-channel signals and the videos of qualified guests."""
        guests = self._guests
        if guests is None:
            return GuestSyncResult()
        return self._job(KIND_GUESTS, trigger, lambda: guests.discover(self._yt))

    def refresh_data(self, trigger: str) -> RefreshResult:
        """Re-read the oldest videos and channels: YouTube allows keeping them 30 days at most."""
        return self._job(
            KIND_REFRESH,
            trigger,
            lambda: refresh(self._yt, self._sessions, self._retention, self._clock),
        )

    def purge_expired(self) -> None:
        """Delete what couldn't be refreshed in time. Local only: runs even when disconnected."""
        purge_expired(self._sessions, self._retention, self._clock())

    @property
    def is_running(self) -> bool:
        return self._lock.locked()

    # --- job runner ----------------------------------------------------------------------

    def _job(self, kind: str, trigger: str, fn: Callable[[], R]) -> R:
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("A sync is already running.")
        try:
            units_before = self._yt.units_spent
            start = time.perf_counter()
            with self._sessions.begin() as s:
                run = SyncRun(kind=kind, trigger=trigger, started_at=self._clock())
                s.add(run)
                s.flush()
                run_id = run.id
            log.info("sync started", extra={"kind": kind, "trigger": trigger})
            try:
                result = fn()
            except Exception as exc:
                self._finish(run_id, "error", units_before, f"{type(exc).__name__}: {exc}")
                log.exception("sync failed", extra={"kind": kind})
                raise
            result = replace(
                result,
                units=self._yt.units_spent - units_before,
                seconds=round(time.perf_counter() - start, 2),
            )
            self._finish(run_id, "ok", units_before, result.summary())
            log.info("sync finished", extra={"kind": kind, **asdict(result)})
            return result
        finally:
            self._lock.release()

    def _finish(self, run_id: int, status: str, units_before: int, summary: str) -> None:
        with self._sessions.begin() as s:
            run = s.get(SyncRun, run_id)
            assert run is not None
            run.status = status
            run.finished_at = self._clock()
            run.units = self._yt.units_spent - units_before
            run.summary = summary

    # --- subscriptions -------------------------------------------------------------------

    def _subscriptions(self) -> SubscriptionSyncResult:
        # Fetch everything first: a failure halfway must not mark channels as unsubscribed.
        remote = fetch_subscriptions(self._yt)
        with self._sessions.begin() as s:
            added, removed = apply_subscriptions(s, remote, self._clock())
        return SubscriptionSyncResult(total=len(remote), added=added, removed=removed)

    # --- catalogs ------------------------------------------------------------------------

    def _active_channel_ids(self, *, catalog_synced: bool) -> list[str]:
        synced = Channel.catalog_synced_at.is_not(None)
        with self._sessions() as s:
            return list(
                s.scalars(
                    select(Channel.id)
                    .join(Subscription, Subscription.channel_id == Channel.id)
                    .where(
                        Subscription.user_id == DEFAULT_USER_ID,
                        Subscription.active.is_(True),
                        synced if catalog_synced else ~synced,
                    )
                    .order_by(Channel.id)
                )
            )

    def pending_catalog_count(self) -> int:
        return len(self._active_channel_ids(catalog_synced=False))

    def _has_room(self) -> bool:
        return self._yt.quota.has_room_for_big_jobs()

    def _catalogs(self) -> CatalogSyncResult:
        pending = self._active_channel_ids(catalog_synced=False)
        # Pass 1: the newest videos of every new channel, so the feed works within minutes and,
        # if we run out of quota, only old videos are missing.
        new, unavailable = self._first_pass([c for c in pending if not self._known_ids(c)])
        # Pass 2: the rest of each catalog, newest first, saved every 50 videos. Stops while
        # the daily reserve is left; the scheduler goes on another day.
        for channel_id in pending:
            if not self._has_room():
                return CatalogSyncResult(len(pending), new, unavailable, paused=True)
            try:
                n, u = self._store_new_videos(channel_id, mode=MODE_FULL)
            except QuotaExhaustedError:
                raise
            except YouTubeApiError as exc:
                # One broken channel mustn't stop the others (it's tried again next time).
                log.warning(
                    "catalog download failed for a channel",
                    extra={"channel_id": channel_id, "status": exc.status},
                )
                continue
            new, unavailable = new + n, unavailable + u
        return CatalogSyncResult(channels=len(pending), videos_new=new, unavailable=unavailable)

    def _rss_ids(self, channel_id: str) -> list[str] | None:
        """The channel's latest long-form uploads from its free RSS feed (None if it failed)."""
        try:
            return self._rss.playlist_video_ids(long_form_playlist_id(channel_id))
        except (httpx.HTTPError, ET.ParseError) as exc:
            log.warning("rss read failed", extra={"channel_id": channel_id, "error": str(exc)})
            return None

    def _first_pass(self, channel_ids: list[str]) -> tuple[int, int]:
        """Newest videos of new channels: ids from RSS (free), details in batches of 50 mixing
        channels (~1 unit per 3 channels instead of 2 per channel through the playlist)."""
        if not channel_ids:
            return 0, 0
        with ThreadPoolExecutor(max_workers=self._settings.rss_workers) as pool:
            feeds = dict(zip(channel_ids, pool.map(self._rss_ids, channel_ids), strict=True))
        owner = {vid: cid for cid, ids in feeds.items() if ids for vid in ids}
        ids = list(owner)
        new = unavailable = 0
        for start in range(0, len(ids), MAX_RESULTS):
            batch = ids[start : start + MAX_RESULTS]
            details = fetch_video_details(self._yt, batch)
            now = self._clock()
            with self._sessions.begin() as s:
                for channel_id in dict.fromkeys(owner[i] for i in batch):
                    mine = [i for i in batch if owner[i] == channel_id]
                    found = [details[i] for i in mine if i in details]
                    missing = [i for i in mine if i not in details]
                    new += upsert_videos(s, channel_id, found, now)
                    store_unavailable(s, channel_id, missing, now)
                    unavailable += len(missing)
        with self._sessions.begin() as s:
            for channel_id, feed in feeds.items():
                if feed is not None:
                    channel = s.get(Channel, channel_id)
                    assert channel is not None
                    channel.rss_checked_at = self._clock()
        # RSS failed for these: take their newest videos from the playlist instead.
        for channel_id in (c for c, feed in feeds.items() if feed is None):
            n, u = self._store_new_videos(channel_id, mode=MODE_RECENT)
            new, unavailable = new + n, unavailable + u
        log.info("first pass", extra={"channels": len(channel_ids), "videos": len(ids)})
        return new, unavailable

    def _known_ids(self, channel_id: str) -> set[str]:
        with self._sessions() as s:
            return set(s.scalars(select(Video.id).where(Video.channel_id == channel_id)))

    def _store_new_videos(
        self, channel_id: str, *, mode: str, candidate_ids: list[str] | None = None
    ) -> tuple[int, int]:
        """Fetch and store videos of a channel we don't know yet. Returns (new, unavailable).

        Modes: ``recent`` = newest page only; ``full`` = whole playlist (marks the catalog as
        downloaded); ``catch_up`` = playlist until the first known video; ``rss`` = only
        ``candidate_ids``. Videos are saved in batches of 50, newest first, so a stop
        (e.g. quota) keeps everything fetched so far.
        """
        known = self._known_ids(channel_id)
        playlist = long_form_playlist_id(channel_id)
        if mode == MODE_RSS:
            ids = candidate_ids or []
        elif mode == MODE_RECENT:
            ids = list_playlist_video_ids(
                self._yt, playlist, limit=self._settings.catalog_first_pass_videos
            )
        elif mode == MODE_CATCH_UP:
            ids = list_playlist_video_ids(self._yt, playlist, stop_at=known)
        else:
            cap = self._settings.catalog_max_videos
            ids = list_playlist_video_ids(self._yt, playlist, limit=cap or None)
        to_fetch = [i for i in ids if i not in known]

        new = unavailable = 0
        for start in range(0, len(to_fetch), MAX_RESULTS):
            batch = to_fetch[start : start + MAX_RESULTS]
            details = fetch_video_details(self._yt, batch)
            missing = [i for i in batch if i not in details]
            now = self._clock()
            with self._sessions.begin() as s:
                new += upsert_videos(s, channel_id, details.values(), now)
                # Remember unavailable ids (private/deleted) so we don't pay for them again.
                store_unavailable(s, channel_id, missing, now)
            unavailable += len(missing)

        with self._sessions.begin() as s:
            channel = s.get(Channel, channel_id)
            assert channel is not None
            if mode == MODE_FULL:
                channel.catalog_synced_at = self._clock()
            channel.rss_checked_at = self._clock()
        log.info(
            "channel videos stored",
            extra={
                "channel_id": channel_id,
                "listed": len(ids),
                "new": new,
                "unavailable": unavailable,
                "mode": mode,
            },
        )
        return new, unavailable

    # --- new uploads (RSS) ---------------------------------------------------------------

    def _new_uploads(self) -> RssSyncResult:
        result = RssSyncResult()
        for channel_id in self._active_channel_ids(catalog_synced=True):
            playlist = long_form_playlist_id(channel_id)
            try:
                rss_ids = self._rss.playlist_video_ids(playlist)
            except (httpx.HTTPError, ET.ParseError) as exc:
                log.warning("rss check failed", extra={"channel_id": channel_id, "error": str(exc)})
                result = replace(result, failures=result.failures + 1)
                continue
            known = self._known_ids(channel_id)
            unknown = [i for i in rss_ids if i not in known]
            gap = len(rss_ids) >= RSS_MAX_ITEMS and len(unknown) == len(rss_ids) and known
            if gap:
                # More new uploads than the feed shows: list the playlist until a known video.
                new, _ = self._store_new_videos(channel_id, mode=MODE_CATCH_UP)
                result = replace(result, catch_ups=result.catch_ups + 1)
            elif unknown:
                new, _ = self._store_new_videos(channel_id, mode=MODE_RSS, candidate_ids=unknown)
            else:
                new = 0
                with self._sessions.begin() as s:
                    channel = s.get(Channel, channel_id)
                    assert channel is not None
                    channel.rss_checked_at = self._clock()
            result = replace(
                result, channels=result.channels + 1, videos_new=result.videos_new + new
            )
        return result

    # --- scheduling ----------------------------------------------------------------------

    def last_run(self, kind: str = KIND_SUBSCRIPTIONS) -> SyncRun | None:
        with self._sessions() as s:
            return s.scalars(
                select(SyncRun)
                .where(SyncRun.kind == kind)
                .order_by(SyncRun.started_at.desc(), SyncRun.id.desc())
                .limit(1)
            ).first()

    def _due(self, kind: str, interval: timedelta) -> bool:
        """Due if never run, or the last attempt (ok or failed) is older than the interval."""
        last = self.last_run(kind)
        return last is None or self._clock() - last.started_at >= interval

    def subscriptions_due(self) -> bool:
        return self._due(
            KIND_SUBSCRIPTIONS, timedelta(hours=self._settings.subscriptions_interval_hours)
        )

    def catalogs_due(self) -> bool:
        # Retry pending channels after a failure, but not more often than the RSS interval.
        # A channel never downloaded is always due (its first pass is cheap); finishing the
        # whole catalogs waits while only the quota reserve is left.
        pending = self._active_channel_ids(catalog_synced=False)
        if not pending:
            return False
        first_pass = any(not self._known_ids(c) for c in pending)
        return (first_pass or self._has_room()) and self._due(
            KIND_CATALOG, timedelta(minutes=self._settings.rss_interval_minutes)
        )

    def rss_due(self) -> bool:
        return self._due(KIND_RSS, timedelta(minutes=self._settings.rss_interval_minutes))

    def guests_due(self) -> bool:
        if self._guests is None or self._guests.settings.share <= 0:
            return False
        if self.pending_catalog_count() > 0:
            return False  # mentions come from the catalogs: wait until they are complete
        if not self._has_room():
            return False  # guests are extra: never from the reserve
        return self._due(KIND_GUESTS, timedelta(hours=self._guests.settings.interval_hours))

    def refresh_due(self) -> bool:
        # Also while catalogs are still downloading: with ~1,000 channels that takes weeks, and
        # the first videos would pass YouTube's 30 days. Only old data is re-read (cheap).
        return self._due(KIND_REFRESH, timedelta(hours=self._retention.refresh_interval_hours))

    def run_scheduled(self) -> None:
        jobs: list[tuple[Callable[[], bool], Callable[[str], object]]] = [
            (self.subscriptions_due, self.sync_subscriptions),
            (self.catalogs_due, self.sync_catalogs),
            (self.rss_due, self.check_new_uploads),
            (self.refresh_due, self.refresh_data),
            (self.guests_due, self.discover_guests),
        ]
        for due, job in jobs:
            if not due():
                continue
            try:
                job("schedule")
            except NotConnectedError:
                log.info("scheduled sync skipped: not connected")
                return
            except SyncAlreadyRunningError:
                log.info("scheduled sync skipped: another sync is running")
                return
            except Exception:  # already logged and recorded in sync_run
                return


async def scheduler_loop(
    service: SyncService, tick_seconds: float, connected: Callable[[], bool]
) -> None:
    """Background loop started with the app."""
    while True:
        try:
            # YouTube's time limits apply whether or not Google is connected.
            await asyncio.to_thread(service.purge_expired)
        except Exception:
            log.exception("purge of expired data failed")
        try:
            if connected():
                await asyncio.to_thread(service.run_scheduled)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(tick_seconds)
