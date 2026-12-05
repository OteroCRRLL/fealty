"""The feed algorithm (docs/architecture.md, section 5).

Pure functions over in-memory candidates, so the behaviour can be tested statistically.
No learning: only the catalog, explicit preferences and what was shown in this session
shape the result.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from fealty.config import FeedSettings, FilterSettings

SLOT_FRESH = "fresh"
SLOT_REGULAR = "regular"
SLOT_GUEST = "guest"


@dataclass(frozen=True)
class Candidate:
    video_id: str
    channel_id: str
    published_at: datetime
    # 0 = the channel's newest video, 1 = the one before, ...
    rank: int


@dataclass(frozen=True)
class FeedPick:
    video_id: str
    channel_id: str
    slot: str


Catalog = dict[str, list[Candidate]]


def rank_catalog(rows: Iterable[tuple[str, str, datetime]]) -> Catalog:
    """Group (video_id, channel_id, published_at) by channel, newest first, with ranks."""
    by_channel: dict[str, list[tuple[datetime, str]]] = {}
    for video_id, channel_id, published_at in rows:
        by_channel.setdefault(channel_id, []).append((published_at, video_id))
    catalog: Catalog = {}
    for channel_id, videos in by_channel.items():
        videos.sort(reverse=True)
        catalog[channel_id] = [
            Candidate(video_id, channel_id, published_at, rank)
            for rank, (published_at, video_id) in enumerate(videos)
        ]
    return catalog


def age_weight(rank: int, half_life_uploads: float) -> float:
    """A video's weight halves every ``half_life_uploads`` newer uploads of its channel."""
    return 0.5 ** (rank / half_life_uploads)


def pick_in_channel(videos: list[Candidate], cfg: FeedSettings, rng: random.Random) -> Candidate:
    """Choose one video of a channel: usually a recent one, sometimes any ("old gem")."""
    if rng.random() < cfg.explore_share:
        return rng.choice(videos)
    weights = [age_weight(v.rank, cfg.half_life_uploads) for v in videos]
    return rng.choices(videos, weights=weights)[0]


def build_feed(
    catalog: Catalog,
    excluded: set[str],
    boosted: set[str],
    now: datetime,
    cfg: FeedSettings,
    rng: random.Random,
    fresh_done: set[str] | None = None,
) -> list[FeedPick]:
    """Build one feed of up to ``cfg.size`` videos.

    1. Fresh slots (up to ``fresh_share``): channels with uploads in the last ``fresh_days``,
       drawn without repetition. A channel weighs ``1 / n ** fresh_damping``, where ``n`` is
       its number of uploads in that window (so daily uploaders don't win every time), times
       ``boost_weight`` if boosted. Its newest unseen video is used. Channels in
       ``fresh_done`` (already given a fresh slot this session) are skipped unless boosted,
       so a channel that uploads daily doesn't take a fresh slot on every refresh.
    2. Regular slots: channels drawn uniformly without repetition (so big channels don't
       crowd out small ones), then a video by age weight within the channel.
    3. Shuffled.
    Ranks come from the full catalog, so excluding a video doesn't make older ones "newer".
    """
    remaining: dict[str, list[Candidate]] = {}
    for channel_id, videos in catalog.items():
        left = [v for v in videos if v.video_id not in excluded]
        if left:
            remaining[channel_id] = left

    picks: list[FeedPick] = []
    used_channels: set[str] = set()

    def take(candidate: Candidate, slot: str) -> None:
        picks.append(FeedPick(candidate.video_id, candidate.channel_id, slot))
        used_channels.add(candidate.channel_id)
        left = [v for v in remaining[candidate.channel_id] if v.video_id != candidate.video_id]
        if left:
            remaining[candidate.channel_id] = left
        else:
            del remaining[candidate.channel_id]

    # 1. Fresh slots.
    fresh_cut = now - timedelta(days=cfg.fresh_days)
    fresh_counts = {
        cid: sum(v.published_at >= fresh_cut for v in videos) for cid, videos in catalog.items()
    }
    fresh_slots = round(cfg.size * cfg.fresh_share)
    for _ in range(fresh_slots):
        options = [
            cid
            for cid, videos in remaining.items()
            if cid not in used_channels
            and videos[0].published_at >= fresh_cut
            and (cid in boosted or cid not in (fresh_done or set()))
        ]
        if not options:
            break
        weights = [
            (cfg.boost_weight if cid in boosted else 1.0)
            / max(fresh_counts[cid], 1) ** cfg.fresh_damping
            for cid in options
        ]
        channel_id = rng.choices(options, weights=weights)[0]
        take(remaining[channel_id][0], SLOT_FRESH)

    # 2. Regular slots.
    while len(picks) < cfg.size and remaining:
        options = [cid for cid in remaining if cid not in used_channels]
        if not options:
            # Every channel already has a video in this feed: allow a second round.
            used_channels.clear()
            options = list(remaining)
        channel_id = rng.choice(sorted(options))
        take(pick_in_channel(remaining[channel_id], cfg, rng), SLOT_REGULAR)

    rng.shuffle(picks)
    return picks


def pick_replacement(
    catalog: Catalog,
    excluded: set[str],
    channels_in_feed: set[str],
    cfg: FeedSettings,
    rng: random.Random,
) -> FeedPick | None:
    """One video to take the place of an opened one: a regular pick, preferably from a
    channel that isn't already in the feed. None if nothing is left."""
    remaining = {
        cid: left
        for cid, videos in catalog.items()
        if (left := [v for v in videos if v.video_id not in excluded])
    }
    if not remaining:
        return None
    options = sorted(cid for cid in remaining if cid not in channels_in_feed) or sorted(remaining)
    channel_id = rng.choice(options)
    video = pick_in_channel(remaining[channel_id], cfg, rng)
    return FeedPick(video.video_id, channel_id, SLOT_REGULAR)


def place_guests(
    picks: list[FeedPick], guests: list[FeedPick], min_position: int, rng: random.Random
) -> list[FeedPick]:
    """Insert guest picks at random positions: never before ``min_position``, never two in a
    row. Guests that don't fit under those rules are dropped."""
    k = len(guests)

    def free_positions(k: int) -> int:
        total = len(picks) + k
        return total - min(min_position, total)

    # k guests need 2k - 1 positions so that none are adjacent.
    while k > 0 and free_positions(k) < 2 * k - 1:
        k -= 1
    if k == 0:
        return list(picks)
    total = len(picks) + k
    start = min(min_position, total)
    # Classic trick: choose k of (n - k + 1) slots, then spread them by their index.
    chosen = sorted(rng.sample(range(free_positions(k) - k + 1), k))
    positions = {start + c + i: guests[i] for i, c in enumerate(chosen)}
    regular = iter(picks)
    return [positions[i] if i in positions else next(regular) for i in range(total)]


DURATION_ANY = "any"
DURATION_SHORT = "short"
DURATION_MEDIUM = "medium"
DURATION_LONG = "long"
DURATIONS = (DURATION_ANY, DURATION_SHORT, DURATION_MEDIUM, DURATION_LONG)
CHANNEL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class SessionFilters:
    """What the user wants right now. Never stored: only this tab's feeds use them."""

    duration: str = DURATION_ANY
    new_only: bool = False
    # Only this channel (picked in the sidebar). None = all channels.
    channel: str | None = None

    @classmethod
    def parse(
        cls, duration: str | None, new_only: str | bool | None, channel: str | None = None
    ) -> SessionFilters:
        """From request parameters; anything unknown means "no filter"."""
        d = duration if duration in DURATIONS else DURATION_ANY
        flag = new_only if isinstance(new_only, bool) else (new_only or "") in ("1", "true", "on")
        c = channel if channel and CHANNEL_ID_RE.match(channel) else None
        return cls(d, flag, c)

    @property
    def active(self) -> bool:
        return self.duration != DURATION_ANY or self.new_only or self.channel is not None

    def allows(
        self,
        published_at: datetime,
        duration_seconds: int | None,
        now: datetime,
        cfg: FilterSettings,
        fresh_days: float,
        channel_id: str | None = None,
    ) -> bool:
        if self.channel is not None and channel_id != self.channel:
            return False
        if self.new_only and published_at < now - timedelta(days=fresh_days):
            return False
        if self.duration == DURATION_ANY:
            return True
        if duration_seconds is None:
            return False  # unknown length can't match a length filter
        minutes = duration_seconds / 60
        if self.duration == DURATION_SHORT:
            return minutes < cfg.short_max_minutes
        if self.duration == DURATION_LONG:
            return minutes > cfg.long_min_minutes
        return cfg.short_max_minutes <= minutes <= cfg.long_min_minutes
