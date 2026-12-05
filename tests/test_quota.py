from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy.orm import Session, sessionmaker

from fealty.config import QuotaSettings
from fealty.quota import QuotaBudgetExceededError, QuotaTracker
from tests.conftest import FakeClock


def _tracker(sessions: sessionmaker[Session], clock: FakeClock, budget: int = 10) -> QuotaTracker:
    return QuotaTracker(sessions, QuotaSettings(daily_budget=budget), clock)


def test_quota_day_follows_pacific_time(sessions: sessionmaker[Session]) -> None:
    # 07:30 UTC on Dec 5 is still Dec 4 in California (UTC-8 in winter).
    clock = FakeClock(datetime(2026, 12, 5, 7, 30))
    assert _tracker(sessions, clock).quota_day() == date(2026, 12, 4)
    clock.now = datetime(2026, 12, 5, 8, 30)
    assert _tracker(sessions, clock).quota_day() == date(2026, 12, 5)


def test_record_accumulates_per_endpoint(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    q = _tracker(sessions, clock)
    q.record("subscriptions.list", 1)
    q.record("subscriptions.list", 1)
    q.record("videos.list", 1)
    assert q.used_today() == 3
    assert q.by_endpoint_today() == {"subscriptions.list": 2, "videos.list": 1}


def test_usage_resets_on_new_quota_day(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    q = _tracker(sessions, clock)
    q.record("videos.list", 5)
    clock.advance(days=1)
    assert q.used_today() == 0


def test_check_blocks_calls_over_budget(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    q = _tracker(sessions, clock, budget=3)
    q.record("videos.list", 3)
    with pytest.raises(QuotaBudgetExceededError):
        q.check(1)


def test_check_allows_exactly_reaching_budget(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    q = _tracker(sessions, clock, budget=3)
    q.record("videos.list", 2)
    q.check(1)  # 2 + 1 == budget: allowed
