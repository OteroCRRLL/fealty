"""Tracks YouTube API units per quota day and enforces our own daily budget."""

from __future__ import annotations

import logging
from datetime import UTC, date
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from mytube.clock import Clock, utcnow
from mytube.config import QuotaSettings
from mytube.models import QuotaUsage

log = logging.getLogger(__name__)


class QuotaBudgetExceededError(RuntimeError):
    """Our own daily budget would be exceeded by the next call."""


class QuotaTracker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: QuotaSettings,
        clock: Clock = utcnow,
    ) -> None:
        self._sessions = session_factory
        self._budget = settings.daily_budget
        self._tz = ZoneInfo(settings.reset_timezone)
        self._clock = clock

    @property
    def budget(self) -> int:
        return self._budget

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

    def check(self, cost: int) -> None:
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
