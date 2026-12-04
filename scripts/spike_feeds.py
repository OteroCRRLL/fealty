"""Phase 0 spike: do the unofficial per-channel playlists separate Shorts and lives?

For each sample channel it fetches (all free, no API key):
- the channel RSS feed (latest ~15 uploads of any kind),
- the RSS feeds of the playlists UULF (long-form), UUSH (Shorts) and UULV (lives),
and classifies every video from the channel feed with an independent check:
``/shorts/<id>`` answers 200 for a Short and redirects for anything else.

Usage: uv run python scripts/spike_feeds.py [CHANNEL_ID ...]
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx

RSS_URL = "https://www.youtube.com/feeds/videos.xml"
SHORTS_URL = "https://www.youtube.com/shorts/{video_id}"
NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
PLAYLIST_PREFIXES = {"long": "UULF", "shorts": "UUSH", "lives": "UULV"}

DEFAULT_CHANNELS = {
    "UCBJycsmduvYEL83R_U4JriQ": "MKBHD",
    "UCHnyfMqiRRG1u-2MsSQLbXA": "Veritasium",
    "UCsXVk37bltHxD1rDPwtNM8Q": "Kurzgesagt",
    "UCXuqSBlHAE6Xw-yeJA0Tunw": "Linus Tech Tips",
    "UCY1kMZp36IQSyNx_9h4mpCg": "Mark Rober",
}


@dataclass
class ChannelReport:
    name: str
    status: dict[str, int] = field(default_factory=dict)
    feed_ids: list[str] = field(default_factory=list)
    playlist_ids: dict[str, set[str]] = field(default_factory=dict)
    is_short: dict[str, bool | None] = field(default_factory=dict)


def fetch_ids(client: httpx.Client, params: dict[str, str]) -> tuple[int, list[str]]:
    resp = client.get(RSS_URL, params=params)
    if resp.status_code != 200:
        return resp.status_code, []
    root = ET.fromstring(resp.text)
    ids = [e.findtext("yt:videoId", namespaces=NS) or "" for e in root.findall("atom:entry", NS)]
    return 200, ids


def check_short(client: httpx.Client, video_id: str) -> bool | None:
    """True = Short, False = not a Short, None = could not tell."""
    resp = client.head(SHORTS_URL.format(video_id=video_id), follow_redirects=False)
    if resp.status_code == 200:
        return True
    location = resp.headers.get("location", "")
    if resp.status_code in (301, 302, 303, 307, 308) and "/watch" in location:
        return False
    # e.g. a redirect to the EU cookie-consent page: that tells us nothing.
    return None


def run(channels: dict[str, str]) -> list[ChannelReport]:
    reports = []
    headers = {"User-Agent": "Mozilla/5.0 (spike script)"}
    # Without this cookie, EU requests are redirected to consent.youtube.com.
    cookies = {"SOCS": "CAI"}
    with httpx.Client(headers=headers, cookies=cookies, timeout=20) as client:
        for channel_id, name in channels.items():
            rep = ChannelReport(name=name)
            rep.status["channel"], rep.feed_ids = fetch_ids(client, {"channel_id": channel_id})
            suffix = channel_id[2:]
            for kind, prefix in PLAYLIST_PREFIXES.items():
                code, ids = fetch_ids(client, {"playlist_id": prefix + suffix})
                rep.status[kind] = code
                rep.playlist_ids[kind] = set(ids)
            for vid in rep.feed_ids:
                rep.is_short[vid] = check_short(client, vid)
            reports.append(rep)
    return reports


def print_report(reports: list[ChannelReport]) -> None:
    for rep in reports:
        print(f"\n## {rep.name}")
        print(f"HTTP status: {rep.status}")
        counts = {k: len(v) for k, v in rep.playlist_ids.items()}
        print(f"channel feed: {len(rep.feed_ids)} videos; playlist feeds: {counts}")
        pl = rep.playlist_ids
        print(
            f"overlap UULF&UUSH={len(pl['long'] & pl['shorts'])} "
            f"UULF&UULV={len(pl['long'] & pl['lives'])} "
            f"UUSH&UULV={len(pl['shorts'] & pl['lives'])}"
        )
        problems = 0
        for vid in rep.feed_ids:
            short = rep.is_short[vid]
            in_long = vid in rep.playlist_ids["long"]
            in_shorts = vid in rep.playlist_ids["shorts"]
            in_lives = vid in rep.playlist_ids["lives"]
            flag = ""
            if short is None:
                flag = "  <-- UNKNOWN: Shorts check inconclusive"
            elif short and in_long:
                flag = "  <-- PROBLEM: Short inside UULF"
            elif short is False and in_shorts:
                flag = "  <-- PROBLEM: non-Short inside UUSH"
            elif short is False and not in_long and not in_lives:
                flag = "  <-- PROBLEM: long-form video missing from UULF"
            elif not (in_long or in_shorts or in_lives):
                flag = "  <-- not in any playlist feed"
            problems += bool(flag)
            print(
                f"  {vid}  short={short!s:5}  UULF={in_long!s:5}  "
                f"UUSH={in_shorts!s:5}  UULV={in_lives!s:5}{flag}"
            )
        print(f"flagged: {problems}")


if __name__ == "__main__":
    args = sys.argv[1:]
    chans = {c: c for c in args} if args else DEFAULT_CHANNELS
    print_report(run(chans))
