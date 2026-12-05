"""Guest channels: channels you don't follow that several creators you follow recommend.

Signals (see docs/architecture.md, section 6, and spike 4 in docs/spikes.md):
- *featured*: a subscribed channel lists it on its channel page (channelSections.list);
- *mention*: a subscribed channel links it or @-mentions it in a video description.

Signals are counted per **creator**, not per channel: subscribed channels that feature each
other (e.g. a main channel and its clips channel) are one creator, so they recommend once.
A creator who points at a huge number of channels (e.g. a reaction channel crediting every
video it reacts to) is not recommending all of them: its vote is scaled down by
``wide_creator_links / channels it points at`` (spike 4c). A guest needs ``min_signals`` votes.
Nothing here learns from what you watch.
"""

from __future__ import annotations

import logging
import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import (
    fetch_video_details,
    list_playlist_video_ids,
    long_form_playlist_id,
    upsert_videos,
)
from fealty.clock import Clock, utcnow
from fealty.config import GuestSettings
from fealty.feed import SLOT_GUEST, FeedPick
from fealty.models import (
    DEFAULT_USER_ID,
    Channel,
    ChannelLink,
    GuestPref,
    HandleLookup,
    Subscription,
    Video,
)
from fealty.youtube import MAX_RESULTS, YouTubeApiError, YouTubeClient

log = logging.getLogger(__name__)

KIND_FEATURED = "featured"
KIND_MENTION = "mention"

CHANNEL_LINK_RE = re.compile(r"youtube\.com/channel/(UC[\w-]{22})")
# "@name" on its own or in a youtube.com/@name link; not e-mail addresses (a@b.com).
HANDLE_RE = re.compile(r"(?:youtube\.com/|(?<![\w.]))@([A-Za-z0-9._-]{3,30})")


def extract_mentions(text: str) -> tuple[set[str], set[str]]:
    """(channel ids linked, @handles mentioned) in a description. Handles are lower-case."""
    ids = set(CHANNEL_LINK_RE.findall(text))
    handles = {h.lower().rstrip("._-") for h in HANDLE_RE.findall(text)}
    return ids, {h for h in handles if len(h) >= 3}


def creator_groups(channel_ids: Iterable[str], links: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Group channels that feature each other (either direction) as one creator.

    Returns channel id -> group id (the smallest channel id of the group).
    """
    parent = {cid: cid for cid in channel_ids}

    def root(cid: str) -> str:
        while parent[cid] != cid:
            parent[cid] = parent[parent[cid]]
            cid = parent[cid]
        return cid

    for a, b in links:
        if a in parent and b in parent:
            ra, rb = root(a), root(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return {cid: root(cid) for cid in parent}


@dataclass(frozen=True)
class Guest:
    channel_id: str
    title: str | None  # None until its details are downloaded
    sources: frozenset[str]  # subscribed channels recommending it
    groups: frozenset[str]  # ...grouped by creator
    dismissed: bool = False
    shown_count: int = 0
    # Sum of its recommending creators' votes (each <= 1). None = one vote per creator.
    votes: float | None = None

    @property
    def score(self) -> float:
        return len(self.groups) if self.votes is None else self.votes


@dataclass(frozen=True)
class GuestVideo:
    video_id: str
    published_at: datetime
    view_count: int | None


@dataclass(frozen=True)
class GuestSyncResult:
    featured_checked: int = 0
    handles_looked_up: int = 0
    candidates: int = 0
    guests: int = 0
    channels_refreshed: int = 0
    videos_new: int = 0
    units: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.guests} guests of {self.candidates} candidates, "
            f"{self.featured_checked} featured pages read, {self.handles_looked_up} handles "
            f"looked up, {self.channels_refreshed} guests refreshed ({self.videos_new} new "
            f"videos), {self.units} units, {self.seconds:.1f}s"
        )


def pick_guest_video(
    videos: list[GuestVideo], cfg: GuestSettings, rng: random.Random, now: datetime
) -> GuestVideo:
    """Its best recent work: one of its most viewed videos of the last ``recent_days``."""
    cut = now - timedelta(days=cfg.recent_days)
    recent = [v for v in videos if v.published_at >= cut] or videos
    top = sorted(recent, key=lambda v: (-(v.view_count or 0), v.video_id))[: cfg.top_videos]
    return rng.choice(top)


def choose_guests(
    guests: list[Guest],
    videos: dict[str, list[GuestVideo]],
    n: int,
    cfg: GuestSettings,
    rng: random.Random,
    now: datetime,
    group_weight: dict[str, float] | None = None,
) -> list[FeedPick]:
    """Up to ``n`` guest picks, one channel at most once.

    A recommending creator is drawn first (uniformly, or by ``group_weight``, its vote),
    then one of the guests it recommends
    (weighted by score, halved every ``skip_half_life`` feeds it was shown without being
    opened). So one creator who mentions many channels doesn't fill the guest slots.
    """
    eligible = {g.channel_id: g for g in guests if videos.get(g.channel_id) and not g.dismissed}
    picks: list[FeedPick] = []
    while len(picks) < n and eligible:
        group_options = sorted({grp for g in eligible.values() for grp in g.groups})
        group = rng.choices(
            group_options, weights=[(group_weight or {}).get(grp, 1.0) for grp in group_options]
        )[0]
        options = sorted(
            (g for g in eligible.values() if group in g.groups), key=lambda g: g.channel_id
        )
        weights = [g.score * 0.5 ** (g.shown_count / cfg.skip_half_life) for g in options]
        guest = rng.choices(options, weights=weights)[0]
        video = pick_guest_video(videos[guest.channel_id], cfg, rng, now)
        picks.append(FeedPick(video.video_id, guest.channel_id, SLOT_GUEST))
        del eligible[guest.channel_id]
    return picks


class GuestService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: GuestSettings,
        clock: Clock = utcnow,
        user_id: int = DEFAULT_USER_ID,
    ) -> None:
        self._sessions = session_factory
        self.settings = settings
        self._clock = clock
        self._user_id = user_id

    # --- reading -------------------------------------------------------------------------

    def _subscribed(self, s: Session) -> set[str]:
        return set(
            s.scalars(
                select(Subscription.channel_id).where(
                    Subscription.user_id == self._user_id, Subscription.active.is_(True)
                )
            )
        )

    def _groups(self, s: Session, subscribed: set[str]) -> dict[str, str]:
        featured = s.execute(
            select(ChannelLink.source_channel_id, ChannelLink.target_channel_id).where(
                ChannelLink.kind == KIND_FEATURED
            )
        ).all()
        return creator_groups(subscribed, [(a, b) for a, b in featured])

    def guests(self, include_dismissed: bool = False, qualified_only: bool = True) -> list[Guest]:
        """Candidates, best first. By default only qualified, not dismissed ones."""
        return self._load(include_dismissed, qualified_only)[0]

    def _load(
        self, include_dismissed: bool, qualified_only: bool
    ) -> tuple[list[Guest], dict[str, float]]:
        """(guests, vote of each recommending creator)."""
        with self._sessions() as s:
            subscribed = self._subscribed(s)
            groups = self._groups(s, subscribed)
            sources: dict[str, set[str]] = defaultdict(set)
            for src, target in s.execute(
                select(ChannelLink.source_channel_id, ChannelLink.target_channel_id)
            ):
                if src in subscribed and target not in subscribed:
                    sources[target].add(src)
            prefs = {
                p.channel_id: p
                for p in s.scalars(select(GuestPref).where(GuestPref.user_id == self._user_id))
            }
            titles = dict(
                s.execute(
                    select(Channel.id, Channel.title).where(Channel.id.in_(list(sources)))
                ).all()
            )
        # A creator's vote: 1, scaled down if it points at more than wide_creator_links channels.
        pointed: dict[str, set[str]] = defaultdict(set)
        for target, srcs in sources.items():
            for src in srcs:
                pointed[groups[src]].add(target)
        cap = self.settings.wide_creator_links
        group_vote = {grp: min(1.0, cap / len(targets)) for grp, targets in pointed.items()}
        result = []
        for cid, srcs in sources.items():
            pref = prefs.get(cid)
            creator_groups_of = frozenset(groups[src] for src in srcs)
            guest = Guest(
                channel_id=cid,
                title=titles.get(cid),
                sources=frozenset(srcs),
                groups=creator_groups_of,
                dismissed=pref is not None and pref.dismissed_at is not None,
                shown_count=pref.shown_count if pref else 0,
                votes=round(sum(group_vote[grp] for grp in creator_groups_of), 2),
            )
            if qualified_only and guest.score < self.settings.min_signals:
                continue
            if guest.dismissed and not include_dismissed:
                continue
            result.append(guest)
        result.sort(key=lambda g: (-g.score, g.title or "", g.channel_id))
        return result, group_vote

    def recommenders(self, channel_ids: Iterable[str]) -> dict[str, list[str]]:
        """Guest channel -> titles of the creators recommending it (one per creator)."""
        wanted = set(channel_ids)
        if not wanted:
            return {}
        with self._sessions() as s:
            subscribed = self._subscribed(s)
            groups = self._groups(s, subscribed)
            titles = dict(
                s.execute(select(Channel.id, Channel.title).where(Channel.id.in_(subscribed))).all()
            )
            by_group: dict[str, dict[str, str]] = defaultdict(dict)
            for src, target in s.execute(
                select(ChannelLink.source_channel_id, ChannelLink.target_channel_id).where(
                    ChannelLink.target_channel_id.in_(wanted)
                )
            ):
                if src in subscribed:
                    # One name per creator: the first channel of the group, alphabetically.
                    group = groups[src]
                    current = by_group[target].get(group)
                    name = titles.get(src, src)
                    if current is None or name < current:
                        by_group[target][group] = name
        return {cid: sorted(names.values()) for cid, names in by_group.items()}

    def pick(
        self,
        excluded: set[str],
        n: int,
        rng: random.Random,
        now: datetime,
        session_counts: Counter[str] | None = None,
        allows: Callable[[datetime, int | None, str], bool] | None = None,
    ) -> list[FeedPick]:
        """Guest picks for a new feed, skipping ``excluded`` videos.

        ``session_counts`` says how often each guest channel was shown in this session: only
        the least shown ones are eligible, so every guest is shown once before any repeats
        (round after round). ``allows`` (session filters) tests (published_at, duration, channel).
        """
        if n <= 0:
            return []
        guests, group_vote = self._load(include_dismissed=False, qualified_only=True)
        if session_counts and guests:
            fewest = min(session_counts.get(g.channel_id, 0) for g in guests)
            guests = [g for g in guests if session_counts.get(g.channel_id, 0) == fewest]
        if not guests:
            return []
        videos: dict[str, list[GuestVideo]] = defaultdict(list)
        with self._sessions() as s:
            for vid, cid, published, views, duration in s.execute(
                select(
                    Video.id,
                    Video.channel_id,
                    Video.published_at,
                    Video.view_count,
                    Video.duration_seconds,
                ).where(
                    Video.channel_id.in_([g.channel_id for g in guests]),
                    Video.available.is_(True),
                    Video.live_content == "none",
                )
            ):
                if vid not in excluded and (allows is None or allows(published, duration, cid)):
                    videos[cid].append(GuestVideo(vid, published, views))
        return choose_guests(guests, videos, n, self.settings, rng, now, group_vote)

    # --- user actions --------------------------------------------------------------------

    def _pref(self, s: Session, channel_id: str) -> GuestPref:
        pref = s.get(GuestPref, (self._user_id, channel_id))
        if pref is None:
            pref = GuestPref(user_id=self._user_id, channel_id=channel_id, shown_count=0)
            s.add(pref)
        return pref

    def set_dismissed(self, channel_id: str, dismissed: bool) -> None:
        with self._sessions.begin() as s:
            self._pref(s, channel_id).dismissed_at = self._clock() if dismissed else None
        log.info(
            "guest dismissed" if dismissed else "guest restored", extra={"channel_id": channel_id}
        )

    def record_shown(self, channel_ids: Iterable[str]) -> None:
        now = self._clock()
        with self._sessions.begin() as s:
            for cid in set(channel_ids):
                pref = self._pref(s, cid)
                pref.shown_count = (pref.shown_count or 0) + 1
                pref.last_shown_at = now

    def record_opened(self, channel_id: str) -> None:
        with self._sessions.begin() as s:
            self._pref(s, channel_id).shown_count = 0

    # --- discovery (API) -----------------------------------------------------------------

    def discover(self, yt: YouTubeClient) -> GuestSyncResult:
        """Refresh signals and the videos of qualified guests. Only stale parts cost quota."""
        now = self._clock()
        stale = now - timedelta(days=self.settings.refresh_days)
        featured_checked = self._read_featured(yt, now, stale)
        looked_up = self._read_mentions(yt, now)
        candidates = self.guests(include_dismissed=True, qualified_only=False)
        guests = [g for g in candidates if g.score >= self.settings.min_signals and not g.dismissed]
        refreshed, new = self._refresh_guest_videos(yt, guests, now, stale)
        return GuestSyncResult(
            featured_checked=featured_checked,
            handles_looked_up=looked_up,
            candidates=len(candidates),
            guests=len(guests),
            channels_refreshed=refreshed,
            videos_new=new,
        )

    def _read_featured(self, yt: YouTubeClient, now: datetime, stale: datetime) -> int:
        with self._sessions() as s:
            due = list(
                s.scalars(
                    select(Channel.id)
                    .join(Subscription, Subscription.channel_id == Channel.id)
                    .where(
                        Subscription.user_id == self._user_id,
                        Subscription.active.is_(True),
                        (Channel.featured_checked_at.is_(None))
                        | (Channel.featured_checked_at < stale),
                    )
                    .order_by(Channel.id)
                )
            )
        for cid in due:
            try:
                body = yt.get("channelSections.list", {"part": "contentDetails", "channelId": cid})
            except YouTubeApiError as exc:
                if exc.status != 404:
                    raise
                body = {}
            targets = {
                target
                for section in body.get("items", [])
                for target in section.get("contentDetails", {}).get("channels", [])
                if target != cid
            }
            with self._sessions.begin() as s:
                s.execute(
                    delete(ChannelLink).where(
                        ChannelLink.source_channel_id == cid, ChannelLink.kind == KIND_FEATURED
                    )
                )
                for target in targets:
                    s.add(
                        ChannelLink(
                            source_channel_id=cid,
                            target_channel_id=target,
                            kind=KIND_FEATURED,
                            updated_at=now,
                        )
                    )
                channel = s.get(Channel, cid)
                if channel is not None:
                    channel.featured_checked_at = now
        return len(due)

    def _read_mentions(self, yt: YouTubeClient, now: datetime) -> int:
        """Scan descriptions of subscribed channels' videos (free) and store mention links.

        A @handle costs 1 unit to turn into a channel id, so only handles mentioned by enough
        creators to qualify are looked up, once each.
        """
        link_sources: dict[str, set[str]] = defaultdict(set)
        handle_sources: dict[str, set[str]] = defaultdict(set)
        with self._sessions() as s:
            subscribed = self._subscribed(s)
            groups = self._groups(s, subscribed)
            for cid, description in s.execute(
                select(Video.channel_id, Video.description).where(
                    Video.channel_id.in_(subscribed), Video.description != ""
                )
            ):
                ids, handles = extract_mentions(description or "")
                for target in ids:
                    link_sources[target].add(cid)
                for handle in handles:
                    handle_sources[handle].add(cid)
            known = {
                h.handle: h.channel_id
                for h in s.scalars(
                    select(HandleLookup).where(HandleLookup.handle.in_(list(handle_sources)))
                )
            }

        to_look_up = sorted(
            h
            for h, srcs in handle_sources.items()
            if h not in known and len({groups[c] for c in srcs}) >= self.settings.min_signals
        )[: self.settings.max_handle_lookups]
        for handle in to_look_up:
            try:
                body = yt.get("channels.list", {"part": "id", "forHandle": handle})
                items = body.get("items", [])
                channel_id = items[0]["id"] if items else None
            except YouTubeApiError as exc:
                if exc.status not in (400, 404):
                    raise
                channel_id = None
            known[handle] = channel_id
            with self._sessions.begin() as s:
                s.merge(HandleLookup(handle=handle, channel_id=channel_id, looked_up_at=now))

        targets: dict[str, set[str]] = defaultdict(set)
        for target, srcs in link_sources.items():
            targets[target] |= srcs
        for handle, srcs in handle_sources.items():
            if channel_id := known.get(handle):
                targets[channel_id] |= srcs
        with self._sessions.begin() as s:
            s.execute(delete(ChannelLink).where(ChannelLink.kind == KIND_MENTION))
            for target, srcs in targets.items():
                for src in srcs:
                    if src != target:
                        s.add(
                            ChannelLink(
                                source_channel_id=src,
                                target_channel_id=target,
                                kind=KIND_MENTION,
                                updated_at=now,
                            )
                        )
        return len(to_look_up)

    def _refresh_guest_videos(
        self, yt: YouTubeClient, guests: list[Guest], now: datetime, stale: datetime
    ) -> tuple[int, int]:
        """Channel details (batches of 50) and recent uploads of guests not refreshed lately."""
        with self._sessions() as s:
            fresh = set(
                s.scalars(
                    select(Channel.id).where(
                        Channel.id.in_([g.channel_id for g in guests]),
                        Channel.guest_videos_at >= stale,
                    )
                )
            )
        due = [g.channel_id for g in guests if g.channel_id not in fresh]
        for start in range(0, len(due), MAX_RESULTS):
            batch = due[start : start + MAX_RESULTS]
            body = yt.get("channels.list", {"part": "snippet", "id": ",".join(batch)})
            with self._sessions.begin() as s:
                for item in body.get("items", []):
                    snippet = item.get("snippet", {})
                    channel = s.get(Channel, item["id"]) or Channel(
                        id=item["id"], first_seen_at=now
                    )
                    channel.title = snippet.get("title", item["id"])
                    channel.description = snippet.get("description", "")
                    thumbs = snippet.get("thumbnails", {})
                    best = thumbs.get("high") or thumbs.get("medium") or thumbs.get("default")
                    channel.thumbnail_url = best.get("url") if best else None
                    channel.refreshed_at = now
                    s.add(channel)
        new = 0
        refreshed = 0
        for cid in due:
            with self._sessions() as s:
                if s.get(Channel, cid) is None:
                    continue  # YouTube didn't return it: closed or terminated channel
            ids = list_playlist_video_ids(
                yt, long_form_playlist_id(cid), limit=self.settings.videos_per_guest
            )
            details = fetch_video_details(yt, ids) if ids else {}
            with self._sessions.begin() as s:
                new += upsert_videos(s, cid, details.values(), now)
                channel = s.get(Channel, cid)
                assert channel is not None
                channel.guest_videos_at = now
            refreshed += 1
        return refreshed, new
