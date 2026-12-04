# ruff: noqa: E501  (one-off measurement script: long report lines are fine)
"""Phase 5 spike: how many guest-channel candidates do the owner's subscriptions produce?

Signals measured:
1. Featured channels on each subscribed channel's page (channelSections.list, 1 unit each).
2. Channels linked (youtube.com/channel/UC...) or @-mentioned in video descriptions (free).

For @handles mentioned by >= 2 subscribed channels it resolves the handle to a channel
(channels.list forHandle, 1 unit each) to drop subscribed channels and see what is left.
It also measures how *repetitive* each mention is: a sponsor appears in many videos of the
same channel, a collaboration in a few.

Usage: uv run python scripts/spike_guests.py   (spends roughly 100 API units)
"""

from __future__ import annotations

import collections
import re
import sys

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from mytube import db
from mytube.config import load_settings
from mytube.google_auth import Credentials, GoogleOAuth, TokenStore
from mytube.models import Channel, Subscription, Video
from mytube.quota import QuotaTracker
from mytube.youtube import YouTubeApiError, YouTubeClient

CHANNEL_LINK = re.compile(r"youtube\.com/channel/(UC[\w-]{22})")
HANDLE = re.compile(r"(?:youtube\.com/|(?<![\w.]))@([A-Za-z0-9._-]{3,30})")
MIN_SIGNALS = 2


def main() -> int:
    settings = load_settings()
    sessions = sessionmaker(db.make_engine(settings.database.path), expire_on_commit=False)
    http = httpx.Client(timeout=settings.sync.http_timeout_seconds)
    store = TokenStore(sessions, settings.google.token_key.get_secret_value())
    oauth = GoogleOAuth(settings.google, settings.oauth_redirect_uri, http)
    yt = YouTubeClient(http, Credentials(oauth, store), QuotaTracker(sessions, settings.quota))

    with sessions() as s:
        subs = dict(
            s.execute(
                select(Channel.id, Channel.title)
                .join(Subscription, Subscription.channel_id == Channel.id)
                .where(Subscription.active.is_(True))
            ).all()
        )
        videos = s.execute(select(Video.channel_id, Video.description)).all()
    videos_per_channel = collections.Counter(cid for cid, _ in videos)

    # 1. Featured channels.
    featured: dict[str, set[str]] = collections.defaultdict(set)
    with_sections = 0
    for cid in subs:
        body = yt.get("channelSections.list", {"part": "contentDetails", "channelId": cid})
        found = {
            ch
            for section in body.get("items", [])
            for ch in section.get("contentDetails", {}).get("channels", [])
        }
        with_sections += bool(found)
        for ch in found - set(subs):
            featured[ch].add(cid)

    # 2. Mentions: per candidate, which subscribed channels mention it and in how many videos.
    links: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    handles: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for cid, description in videos:
        if not description:
            continue
        for ch in set(CHANNEL_LINK.findall(description)) - set(subs):
            links[ch][cid] += 1
        for h in {h.lower().rstrip("._-") for h in HANDLE.findall(description)}:
            handles[h][cid] += 1

    # Resolve popular handles to channel ids.
    resolved: dict[str, str] = {}
    for h, by in handles.items():
        if len(by) < MIN_SIGNALS:
            continue
        try:
            body = yt.get("channels.list", {"part": "id", "forHandle": h})
        except YouTubeApiError:
            continue
        if body.get("items"):
            resolved[h] = body["items"][0]["id"]
    mentions: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for ch, by in links.items():
        mentions[ch].update(by)
    for h, ch in resolved.items():
        if ch not in subs:
            mentions[ch].update(handles[h])

    # Combine signals: distinct subscribed channels pointing at each candidate.
    candidates = set(featured) | {ch for ch, by in mentions.items()}
    score = {ch: len(featured.get(ch, set()) | set(mentions.get(ch, {}))) for ch in candidates}

    def repetitiveness(ch: str) -> float:
        """Max share of a mentioning channel's videos that mention this candidate."""
        by = mentions.get(ch, {})
        return max((n / videos_per_channel[c] for c, n in by.items()), default=0.0)

    qualified = {ch for ch, sc in score.items() if sc >= MIN_SIGNALS}
    print(f"subscribed channels: {len(subs)}; with featured channels: {with_sections}")
    print(
        f"featured candidates: {len(featured)}; mentioned (links + resolved handles): {len(mentions)}"
    )
    print(
        f"handles mentioned by >= {MIN_SIGNALS} channels: {sum(len(b) >= MIN_SIGNALS for b in handles.values())}, resolved: {len(resolved)}, already subscribed: {sum(c in subs for c in resolved.values())}"
    )
    dist = collections.Counter(min(sc, 5) for sc in score.values())
    print(
        "candidates by distinct recommending channels 1/2/3/4/5+:", [dist[i] for i in range(1, 6)]
    )
    print(f"qualified (>= {MIN_SIGNALS} signals): {len(qualified)}")
    both = sum(1 for ch in qualified if ch in featured and ch in mentions)
    print(
        f"  from featured only: {sum(1 for ch in qualified if ch not in mentions)}, mentions only: {sum(1 for ch in qualified if ch not in featured)}, both: {both}"
    )

    names = {}
    ids = sorted(qualified)
    for i in range(0, len(ids), 50):
        body = yt.get(
            "channels.list", {"part": "snippet,statistics", "id": ",".join(ids[i : i + 50])}
        )
        for item in body.get("items", []):
            names[item["id"]] = (
                item["snippet"]["title"],
                int(item["statistics"].get("videoCount", 0)),
            )
    print("\nscore  repet  videos  channel  (recommended by)")
    for ch in sorted(qualified, key=lambda c: (-score[c], repetitiveness(c))):
        title, count = names.get(ch, ("?", 0))
        by = sorted(subs[c] for c in featured.get(ch, set()) | set(mentions.get(ch, {})))
        print(
            f"{score[ch]:>5}  {repetitiveness(ch):>5.2f}  {count:>6}  {title[:30]:<30} ({', '.join(by)[:70]})"
        )
    print(f"\nAPI units spent: {yt.units_spent}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
