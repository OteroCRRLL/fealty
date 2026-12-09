"""Tracks YouTube API units per quota day and enforces our own daily budget."""

from __future__ import annotations

import logging
import random
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from fealty.clock import Clock, utcnow
from fealty.config import QuotaSettings
from fealty.models import QuotaUsage

log = logging.getLogger(__name__)


class QuotaBudgetExceededError(RuntimeError):
    """Our own daily budget would be exceeded by the next call."""


class QuotaTracker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: QuotaSettings,
        clock: Clock = utcnow,
        rng: random.Random | None = None,
    ) -> None:
        self._sessions = session_factory
        self._budget = settings.daily_budget
        self._reserve_share = settings.reserve_share
        self._jitter_minutes = settings.resume_jitter_minutes
        self._tz = ZoneInfo(settings.reset_timezone)
        self._clock = clock
        self._rng = rng or random.Random()
        # Set when Google itself says the project's quota is used up (naive UTC).
        self._paused_until: datetime | None = None

    @property
    def budget(self) -> int:
        return self._budget

    def set_budget(self, budget: int) -> None:
        """Change the daily budget (e.g. the smaller one of Fealty's shared project)."""
        self._budget = budget

    def quota_day(self) -> date:
        """The current quota day, in Google's reset timezone."""
        return self._clock().replace(tzinfo=UTC).astimezone(self._tz).date()

    def used_today(self) -> int:
        day = self.quota_day().isoformat()
        with self._sessions() as s:
            total = s.scalar(
                select(func.coalesce(func.sum(QuotaUsage.units), 0)).where(QuotaUsage.day == day)
            )
        return int(total or 0)

    def by_endpoint_today(self) -> dict[str, int]:
        day = self.quota_day().isoformat()
        with self._sessions() as s:
            rows = s.execute(
                select(QuotaUsage.endpoint, QuotaUsage.units).where(QuotaUsage.day == day)
            ).all()
        return {endpoint: units for endpoint, units in rows}

    def next_reset(self) -> datetime:
        """When Google resets the quota next (midnight in its timezone), as naive UTC."""
        midnight = datetime.combine(self.quota_day() + timedelta(days=1), time(), self._tz)
        return midnight.astimezone(UTC).replace(tzinfo=None)

    def pause_until_reset(self) -> datetime:
        """Google refused a call because the project's quota is used up: stop calling until it
        resets, plus a random delay so the PCs sharing a project don't all retry at once."""
        delay = timedelta(minutes=self._rng.uniform(0, self._jitter_minutes))
        self._paused_until = self.next_reset() + delay
        log.warning("google quota used up: paused", extra={"until": self._paused_until.isoformat()})
        return self._paused_until

    @property
    def paused_until(self) -> datetime | None:
        if self._paused_until is not None and self._clock() >= self._paused_until:
            self._paused_until = None
        return self._paused_until

    def has_room_for_big_jobs(self) -> bool:
        """Whole catalogs and guests leave ``reserve_share`` of the budget for daily work."""
        if self.paused_until is not None:
            return False
        return self.used_today() < self._budget * (1 - self._reserve_share)

    def check(self, cost: int) -> None:
        paused = self.paused_until
        if paused is not None:
            raise QuotaBudgetExceededError(
                f"Google's quota for this project is used up; Fealty tries again after "
                f"{paused:%Y-%m-%d %H:%M} UTC."
            )
        used = self.used_today()
        if used + cost > self._budget:
            log.warning(
                "quota budget exceeded", extra={"used": used, "cost": cost, "budget": self._budget}
            )
            raise QuotaBudgetExceededError(
                f"Daily budget reached ({used}/{self._budget} units); resets at midnight "
                "Pacific Time."
            )

    def record(self, endpoint: str, cost: int) -> None:
        day = self.quota_day().isoformat()
        with self._sessions.begin() as s:
            row = s.get(QuotaUsage, (day, endpoint))
            if row is None:
                row = QuotaUsage(day=day, endpoint=endpoint, units=0, calls=0)
                s.add(row)
            row.units += cost
            row.calls += 1
