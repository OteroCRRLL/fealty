"""Statistical tests of the feed algorithm. Seeded, so they are deterministic."""

from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timedelta

import pytest

from mytube.config import FeedSettings
from mytube.feed import (
    SLOT_FRESH,
    Catalog,
    age_weight,
    build_feed,
    pick_in_channel,
    rank_catalog,
)

NOW = datetime(2026, 12, 4, 12, 0)


def _channel(channel_id: str, count: int, every: timedelta, newest_age: timedelta) -> list:
    """``count`` videos, newest published ``newest_age`` ago, one every ``every``."""
    return [(f"{channel_id}-{i}", channel_id, NOW - newest_age - i * every) for i in range(count)]


def _catalog(*channels: list) -> Catalog:
    return rank_catalog(row for channel in channels for row in channel)


def _cfg(**overrides: float) -> FeedSettings:
    return FeedSettings(**overrides)


def test_rank_catalog_orders_newest_first() -> None:
    catalog = _catalog(_channel("A", 3, timedelta(days=1), timedelta(0)))
    assert [(c.video_id, c.rank) for c in catalog["A"]] == [("A-0", 0), ("A-1", 1), ("A-2", 2)]


def test_age_weight_halves_every_half_life() -> None:
    assert age_weight(0, 50) == 1
    assert age_weight(50, 50) == pytest.approx(0.5)
    assert age_weight(100, 50) == pytest.approx(0.25)


def test_feed_has_requested_size_and_no_duplicates() -> None:
    catalog = _catalog(
        *(_channel(f"C{i}", 100, timedelta(days=3), timedelta(days=30)) for i in range(30))
    )
    feed = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(1))
    assert len(feed) == 24
    assert len({p.video_id for p in feed}) == 24
    assert len({p.channel_id for p in feed}) == 24  # 30 channels: no channel twice


def test_big_channels_do_not_crowd_out_small_ones() -> None:
    """A channel with 8,000 videos and one with 20 appear about equally often."""
    catalog = _catalog(
        _channel("huge", 8000, timedelta(hours=4), timedelta(days=30)),
        _channel("small", 20, timedelta(days=60), timedelta(days=30)),
        *(_channel(f"C{i}", 300, timedelta(days=2), timedelta(days=30)) for i in range(28)),
    )
    rng = random.Random(7)
    counts: Counter[str] = Counter()
    for _ in range(400):
        for pick in build_feed(catalog, set(), set(), NOW, _cfg(), rng):
            counts[pick.channel_id] += 1
    # 30 channels, 24 slots: each channel expected in 80% of feeds (320 of 400).
    assert 280 <= counts["huge"] <= 360
    assert 280 <= counts["small"] <= 360


def test_within_a_fast_channel_recent_videos_dominate_but_old_ones_appear() -> None:
    videos = _catalog(_channel("fast", 3000, timedelta(hours=8), timedelta(0)))["fast"]
    rng = random.Random(3)
    picks = [pick_in_channel(videos, _cfg(), rng).rank for _ in range(5000)]
    recent = sum(r < 100 for r in picks)  # last ~33 days for a 3-a-day channel
    old = sum(r >= 1000 for r in picks)  # older than ~1 year
    # Expected: 85% decay picks * (1 - 0.5**(100/50)) + 15% * 100/3000 = 0.6375 + 0.005.
    assert 0.60 < recent / len(picks) < 0.68
    # Old gems come only from the 15% uniform exploration: ~15% * 2/3 of the catalog.
    assert 0.07 < old / len(picks) < 0.13


def test_slow_channel_keeps_old_videos_alive() -> None:
    """One upload a month: a 2-year-old video is only 24 uploads back, still weighty."""
    videos = _catalog(_channel("slow", 60, timedelta(days=30), timedelta(0)))["slow"]
    rng = random.Random(4)
    picks = [pick_in_channel(videos, _cfg(), rng).rank for _ in range(5000)]
    two_years_or_older = sum(r >= 24 for r in picks) / len(picks)
    assert two_years_or_older > 0.4


def _fresh_world() -> Catalog:
    fresh = [_channel(f"F{i}", 30, timedelta(days=10), timedelta(days=1)) for i in range(15)]
    stale = [_channel(f"S{i}", 30, timedelta(days=10), timedelta(days=60)) for i in range(15)]
    return _catalog(*fresh, *stale)


def test_fresh_slots_take_at_most_their_share() -> None:
    rng = random.Random(5)
    for _ in range(50):
        feed = build_feed(_fresh_world(), set(), set(), NOW, _cfg(), rng)
        fresh = [p for p in feed if p.slot == SLOT_FRESH]
        assert len(fresh) == round(24 * 0.3)  # 15 fresh channels available: share is full
        assert all(p.video_id.endswith("-0") for p in fresh)  # their newest upload


def test_fresh_videos_appear_much_more_than_without_fresh_slots() -> None:
    rng = random.Random(6)
    with_slots = without = 0
    for _ in range(200):
        for p in build_feed(_fresh_world(), set(), set(), NOW, _cfg(), rng):
            with_slots += p.video_id.startswith("F") and p.video_id.endswith("-0")
        for p in build_feed(_fresh_world(), set(), set(), NOW, _cfg(fresh_share=0), rng):
            without += p.video_id.startswith("F") and p.video_id.endswith("-0")
    assert with_slots > 2 * without


def test_without_fresh_videos_regular_slots_fill_the_feed() -> None:
    catalog = _catalog(
        *(_channel(f"S{i}", 30, timedelta(days=10), timedelta(days=60)) for i in range(30))
    )
    feed = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(8))
    assert len(feed) == 24
    assert not [p for p in feed if p.slot == SLOT_FRESH]


def test_boosted_channels_win_fresh_slots_more_often() -> None:
    rng = random.Random(9)
    boosted = {"F0", "F1"}
    counts: Counter[str] = Counter()
    for _ in range(1000):
        for p in build_feed(_fresh_world(), set(), boosted, NOW, _cfg(), rng):
            if p.slot == SLOT_FRESH:
                counts[p.channel_id] += 1
    normal = sum(counts[f"F{i}"] for i in range(2, 15)) / 13
    boosted_avg = (counts["F0"] + counts["F1"]) / 2
    # Weighted draw without replacement (7 of 15 slots): ratio below 3 but clearly above 1.
    assert boosted_avg > 1.6 * normal


def test_boost_does_not_affect_regular_slots() -> None:
    catalog = _catalog(
        *(_channel(f"S{i}", 30, timedelta(days=10), timedelta(days=60)) for i in range(40))
    )
    rng = random.Random(10)
    counts: Counter[str] = Counter()
    for _ in range(500):
        for p in build_feed(catalog, set(), {"S0"}, NOW, _cfg(), rng):
            counts[p.channel_id] += 1
    average = sum(counts.values()) / 40
    assert counts["S0"] < 1.25 * average


def test_excluded_videos_never_appear() -> None:
    catalog = _catalog(
        *(_channel(f"C{i}", 5, timedelta(days=1), timedelta(days=30)) for i in range(10))
    )
    excluded = {f"C{i}-{j}" for i in range(10) for j in range(4)}  # all but the oldest
    feed = build_feed(catalog, excluded, set(), NOW, _cfg(), random.Random(11))
    assert {p.video_id for p in feed} == {f"C{i}-4" for i in range(10)}


def test_few_channels_allow_second_video_per_channel() -> None:
    catalog = _catalog(
        *(_channel(f"C{i}", 50, timedelta(days=1), timedelta(days=30)) for i in range(5))
    )
    feed = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(12))
    assert len(feed) == 24
    per_channel = Counter(p.channel_id for p in feed)
    assert max(per_channel.values()) - min(per_channel.values()) <= 1  # spread evenly


def test_same_seed_same_feed() -> None:
    catalog = _fresh_world()
    a = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(42))
    b = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(42))
    assert a == b


def test_daily_uploaders_do_not_win_every_fresh_slot() -> None:
    """Regression (real data, phase 3): channels uploading daily took a fresh slot in ~every
    feed and appeared in 20 of 20 feeds, vs 8 for others."""
    daily = [_channel(f"D{i}", 60, timedelta(days=1), timedelta(hours=2)) for i in range(3)]
    rare = [_channel(f"R{i}", 30, timedelta(days=30), timedelta(days=2)) for i in range(6)]
    stale = [_channel(f"S{i}", 30, timedelta(days=30), timedelta(days=60)) for i in range(27)]
    catalog = _catalog(*daily, *rare, *stale)
    rng = random.Random(13)
    fresh: Counter[str] = Counter()
    for _ in range(1000):
        for p in build_feed(catalog, set(), set(), NOW, _cfg(), rng):
            if p.slot == SLOT_FRESH:
                fresh[p.channel_id[0]] += 1
    per_daily = fresh["D"] / 3
    per_rare = fresh["R"] / 6
    # 7 daily uploads -> weight 1/sqrt(7); 1 upload -> weight 1.
    assert per_rare > 1.5 * per_daily
    # Without damping, daily uploaders win as often as rare ones (the old behaviour).
    undamped: Counter[str] = Counter()
    for _ in range(1000):
        for p in build_feed(catalog, set(), set(), NOW, _cfg(fresh_damping=0), rng):
            if p.slot == SLOT_FRESH:
                undamped[p.channel_id[0]] += 1
    assert undamped["D"] / 3 > 0.9 * undamped["R"] / 6


def test_channel_gets_one_fresh_slot_per_session_unless_boosted() -> None:
    """Regression (real data, phase 3): within one session a daily uploader won a fresh slot
    on every refresh (20 of 20 feeds)."""
    catalog = _catalog(
        _channel("daily", 60, timedelta(days=1), timedelta(hours=2)),
        *(_channel(f"S{i}", 30, timedelta(days=30), timedelta(days=60)) for i in range(40)),
    )
    picks = build_feed(catalog, set(), set(), NOW, _cfg(), random.Random(1), fresh_done={"daily"})
    assert not [p for p in picks if p.slot == SLOT_FRESH]
    boosted = build_feed(
        catalog, set(), {"daily"}, NOW, _cfg(), random.Random(1), fresh_done={"daily"}
    )
    assert [p.channel_id for p in boosted if p.slot == SLOT_FRESH] == ["daily"]
