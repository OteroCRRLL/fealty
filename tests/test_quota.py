from __future__ import annotations

import random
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


def test_google_reset_is_midnight_pacific(sessions: sessionmaker[Session]) -> None:
    clock = FakeClock(datetime(2026, 12, 5, 7, 30))  # Dec 4, 23:30 in California
    assert _tracker(sessions, clock).next_reset() == datetime(2026, 12, 5, 8, 0)


def test_pause_until_reset_with_a_random_delay(sessions: sessionmaker[Session]) -> None:
    clock = FakeClock(datetime(2026, 12, 5, 12, 0))  # Dec 5, 04:00 in California
    settings = QuotaSettings(daily_budget=100, resume_jitter_minutes=60)
    q = QuotaTracker(sessions, settings, clock, rng=random.Random(1))
    until = q.pause_until_reset()
    assert datetime(2026, 12, 6, 8, 0) <= until <= datetime(2026, 12, 6, 9, 0)
    assert q.paused_until == until
    assert not q.has_room_for_big_jobs()
    with pytest.raises(QuotaBudgetExceededError, match="used up"):
        q.check(1)  # no call is even tried
    clock.now = until
    assert q.paused_until is None
    q.check(1)


def test_installs_sharing_a_project_resume_at_different_times(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    times = {
        QuotaTracker(sessions, QuotaSettings(), clock, rng=random.Random(seed)).pause_until_reset()
        for seed in range(5)
    }
    assert len(times) == 5


def test_room_for_big_jobs_keeps_the_reserve(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    q = QuotaTracker(sessions, QuotaSettings(daily_budget=100, reserve_share=0.2), clock)
    q.record("videos.list", 79)
    assert q.has_room_for_big_jobs()
    q.record("videos.list", 1)
    assert not q.has_room_for_big_jobs()  # the last 20 units are for new uploads and refresh
    q.check(20)  # ...which can still use them
