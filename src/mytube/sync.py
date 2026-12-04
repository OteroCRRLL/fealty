"""Sync jobs: bring local data in line with YouTube."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from mytube.clock import Clock, utcnow
from mytube.config import SyncSettings
from mytube.google_auth import NotConnectedError
from mytube.models import DEFAULT_USER_ID, Channel, Subscription, SyncRun
from mytube.youtube import YouTubeClient

log = logging.getLogger(__name__)

KIND_SUBSCRIPTIONS = "subscriptions"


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
    units: int

    def summary(self) -> str:
        return f"{self.total} channels (+{self.added} / -{self.removed}), {self.units} units"


class SyncAlreadyRunningError(RuntimeError):
    pass


def parse_api_time(value: str | None) -> datetime | None:
    """Parse an API timestamp like '2020-01-02T03:04:05Z' into naive UTC."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(UTC).replace(tzinfo=None)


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
    """Runs sync jobs, one at a time, and records each run."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        youtube: YouTubeClient,
        settings: SyncSettings,
        clock: Clock = utcnow,
    ) -> None:
        self._sessions = session_factory
        self._yt = youtube
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()

    def sync_subscriptions(self, trigger: str) -> SubscriptionSyncResult:
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("A sync is already running.")
        try:
            return self._run_subscriptions(trigger)
        finally:
            self._lock.release()

    def _run_subscriptions(self, trigger: str) -> SubscriptionSyncResult:
        units_before = self._yt.units_spent
        with self._sessions.begin() as s:
            run = SyncRun(kind=KIND_SUBSCRIPTIONS, trigger=trigger, started_at=self._clock())
            s.add(run)
            s.flush()
            run_id = run.id
        log.info("sync started", extra={"kind": KIND_SUBSCRIPTIONS, "trigger": trigger})
        try:
            # Fetch everything first: a failure halfway must not mark channels as unsubscribed.
            remote = fetch_subscriptions(self._yt)
            with self._sessions.begin() as s:
                added, removed = apply_subscriptions(s, remote, self._clock())
        except Exception as exc:
            self._finish(run_id, "error", units_before, f"{type(exc).__name__}: {exc}")
            log.exception("sync failed", extra={"kind": KIND_SUBSCRIPTIONS})
            raise
        result = SubscriptionSyncResult(
            total=len(remote),
            added=added,
            removed=removed,
            units=self._yt.units_spent - units_before,
        )
        self._finish(run_id, "ok", units_before, result.summary())
        log.info(
            "sync finished",
            extra={
                "kind": KIND_SUBSCRIPTIONS,
                "total": result.total,
                "added": added,
                "removed": removed,
                "units": result.units,
            },
        )
        return result

    def _finish(self, run_id: int, status: str, units_before: int, summary: str) -> None:
        with self._sessions.begin() as s:
            run = s.get(SyncRun, run_id)
            assert run is not None
            run.status = status
            run.finished_at = self._clock()
            run.units = self._yt.units_spent - units_before
            run.summary = summary

    def last_run(self, kind: str = KIND_SUBSCRIPTIONS) -> SyncRun | None:
        with self._sessions() as s:
            return s.scalars(
                select(SyncRun)
                .where(SyncRun.kind == kind)
                .order_by(SyncRun.started_at.desc(), SyncRun.id.desc())
                .limit(1)
            ).first()

    def subscriptions_due(self) -> bool:
        """Due if never run, or the last attempt (ok or failed) is older than the interval."""
        last = self.last_run()
        if last is None:
            return True
        interval = timedelta(hours=self._settings.subscriptions_interval_hours)
        return self._clock() - last.started_at >= interval

    def run_scheduled(self) -> None:
        if not self.subscriptions_due():
            return
        try:
            self.sync_subscriptions(trigger="schedule")
        except NotConnectedError:
            log.info("scheduled sync skipped: not connected")
        except SyncAlreadyRunningError:
            log.info("scheduled sync skipped: another sync is running")
        except Exception:  # already logged and recorded in sync_run
            return


async def scheduler_loop(
    service: SyncService, tick_seconds: float, connected: Callable[[], bool]
) -> None:
    """Background loop started with the app."""
    while True:
        try:
            if connected():
                await asyncio.to_thread(service.run_scheduled)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(tick_seconds)
