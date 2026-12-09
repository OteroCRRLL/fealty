from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timedelta
from itertools import pairwise

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from fealty.catalog import RssClient
from fealty.config import FeedSettings, GuestSettings, QuotaSettings, Settings, SyncSettings
from fealty.feed import SLOT_GUEST, SLOT_REGULAR, FeedPick, place_guests
from fealty.feed_service import FeedService
from fealty.formatting import format_names
from fealty.google_auth import Credentials, GoogleOAuth, TokenStore
from fealty.guests import (
    KIND_FEATURED,
    KIND_MENTION,
    Guest,
    GuestService,
    GuestVideo,
    choose_guests,
    creator_groups,
    extract_mentions,
    pick_guest_video,
)
from fealty.models import Channel, ChannelLink, GuestPref, HandleLookup, Subscription, Video
from fealty.quota import QuotaTracker
from fealty.sync import SyncService
from fealty.youtube import YouTubeClient
from tests import fakes
from tests.conftest import FakeClock

NOW = datetime(2026, 12, 1, 12, 0)
CFG = GuestSettings()


# --- pure helpers ----------------------------------------------------------------------------


def test_extract_mentions() -> None:
    text = (
        "Thanks to @Preach_Gaming and youtube.com/@TheActMan! "
        "Old link: https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv "
        "mail me: me@example.com, @ab is too short."
    )
    ids, handles = extract_mentions(text)
    assert ids == {"UCabcdefghijklmnopqrstuv"}
    assert handles == {"preach_gaming", "theactman"}


def test_creator_groups_join_channels_that_feature_each_other() -> None:
    groups = creator_groups(["A", "B", "C", "D"], [("A", "B"), ("C", "X"), ("B", "A")])
    assert groups["A"] == groups["B"]
    assert len({groups["A"], groups["C"], groups["D"]}) == 3


def test_format_names() -> None:
    assert format_names(["A"]) == "A"
    assert format_names(["A", "B"]) == "A and B"
    assert format_names(["A", "B", "C", "D"]) == "A, B and 2 more"


def _regular(n: int) -> list[FeedPick]:
    return [FeedPick(f"r{i}", f"UC{i}", SLOT_REGULAR) for i in range(n)]


def _guest_picks(n: int) -> list[FeedPick]:
    return [FeedPick(f"g{i}", f"G{i}", SLOT_GUEST) for i in range(n)]


@pytest.mark.parametrize("seed", range(50))
def test_guests_never_on_top_nor_back_to_back(seed: int) -> None:
    feed = place_guests(_regular(22), _guest_picks(2), 4, random.Random(seed))
    slots = [p.slot for p in feed]
    assert len(feed) == 24
    assert SLOT_GUEST not in slots[:4]
    assert all(not (a == b == SLOT_GUEST) for a, b in pairwise(slots))
    # Regular cards keep their order.
    assert [p.video_id for p in feed if p.slot == SLOT_REGULAR] == [f"r{i}" for i in range(22)]


def test_guests_that_dont_fit_are_dropped() -> None:
    assert place_guests(_regular(3), _guest_picks(2), 4, random.Random(1)) == _regular(3)
    feed = place_guests(_regular(4), _guest_picks(3), 4, random.Random(1))
    assert [p.slot for p in feed].count(SLOT_GUEST) == 1


def _gv(vid: str, days_ago: int, views: int) -> GuestVideo:
    return GuestVideo(vid, NOW - timedelta(days=days_ago), views)


def test_guest_video_is_among_most_viewed_recent() -> None:
    videos = [
        _gv("old-hit", 900, 10**9),
        _gv("a", 10, 500),
        _gv("b", 20, 400),
        _gv("c", 30, 300),
        _gv("d", 40, 1),
    ]
    picked = {pick_guest_video(videos, CFG, random.Random(s), NOW).video_id for s in range(100)}
    assert picked == {"a", "b", "c"}
    # Nothing recent: fall back to the whole list.
    assert pick_guest_video([_gv("old", 900, 5)], CFG, random.Random(1), NOW).video_id == "old"


def _guest(cid: str, groups: set[str], shown: int = 0) -> Guest:
    return Guest(cid, cid, frozenset(groups), frozenset(groups), shown_count=shown)


def test_one_prolific_creator_does_not_fill_the_guest_slots() -> None:
    # Creator A mentions everybody (like a channel with a huge catalog): 9 guests come from A+B,
    # one from C+D. Picking a creator first gives the C+D guest about half of the slots,
    # instead of 1 in 10.
    guests = [_guest(f"G{i}", {"A", "B"}) for i in range(9)] + [_guest("CD", {"C", "D"})]
    videos = {g.channel_id: [_gv(f"v-{g.channel_id}", 1, 1)] for g in guests}
    picks = Counter(
        choose_guests(guests, videos, 1, CFG, random.Random(s), NOW)[0].channel_id
        for s in range(2000)
    )
    assert 0.45 < picks["CD"] / 2000 < 0.55


def test_guest_channel_once_per_feed_and_needs_videos() -> None:
    guests = [_guest("G1", {"A", "B"}), _guest("G2", {"A", "B"}), _guest("NOVIDEOS", {"A", "B"})]
    videos = {"G1": [_gv("x", 1, 1), _gv("y", 2, 1)], "G2": [_gv("z", 1, 1)]}
    picks = choose_guests(guests, videos, 5, CFG, random.Random(1), NOW)
    assert sorted(p.channel_id for p in picks) == ["G1", "G2"]


def test_guests_shown_without_being_opened_weigh_less() -> None:
    guests = [_guest("FRESH", {"A", "B"}), _guest("SKIPPED", {"A", "B"}, shown=10)]
    videos = {g.channel_id: [_gv(f"v-{g.channel_id}", 1, 1)] for g in guests}
    picks = Counter(
        choose_guests(guests, videos, 1, CFG, random.Random(s), NOW)[0].channel_id
        for s in range(2000)
    )
    # 10 skips = 2 half-lives: weight 1/4, so about 20% of the picks.
    assert 0.15 < picks["SKIPPED"] / 2000 < 0.25


# --- service on a database -------------------------------------------------------------------


def _seed(sessions: sessionmaker[Session]) -> None:
    """Subscribed A, A2 (A's second channel), B, C. Guest candidates G1, G2, G3."""
    with sessions.begin() as s:
        for cid, title in [("A", "Alpha"), ("A2", "Alpha Clips"), ("B", "Beta"), ("C", "Gamma")]:
            s.add(Channel(id=cid, title=title))
            s.add(Subscription(user_id=1, channel_id=cid, active=True))
        s.add(Channel(id="G1", title="Guest One"))
        for i in range(3):
            s.add(Video(id=f"g1-{i}", channel_id="G1", title="t", published_at=NOW, view_count=i))
        links = [
            ("A", "A2", KIND_FEATURED),  # same creator
            ("A", "G1", KIND_MENTION),
            ("B", "G1", KIND_FEATURED),
            ("A", "G2", KIND_MENTION),
            ("A2", "G2", KIND_MENTION),  # same creator twice: score 1, not a guest
            ("C", "G3", KIND_MENTION),
            ("B", "C", KIND_MENTION),  # pointing at a subscribed channel: never a guest
        ]
        for src, target, kind in links:
            s.add(ChannelLink(source_channel_id=src, target_channel_id=target, kind=kind))


@pytest.fixture
def guests(sessions: sessionmaker[Session], clock: FakeClock) -> GuestService:
    _seed(sessions)
    return GuestService(sessions, GuestSettings(), clock)


def test_guests_need_two_distinct_creators(guests: GuestService) -> None:
    result = guests.guests()
    assert [g.channel_id for g in result] == ["G1"]
    assert result[0].score == 2
    everything = {g.channel_id: g.score for g in guests.guests(qualified_only=False)}
    assert everything == {"G1": 2, "G2": 1, "G3": 1}
    assert guests.recommenders(["G1", "G2"]) == {"G1": ["Alpha", "Beta"], "G2": ["Alpha"]}


def test_not_interested_removes_the_guest(guests: GuestService) -> None:
    guests.set_dismissed("G1", True)
    assert guests.guests() == []
    assert [g.dismissed for g in guests.guests(include_dismissed=True)] == [True]
    guests.set_dismissed("G1", False)
    assert [g.channel_id for g in guests.guests()] == ["G1"]


def test_feed_mixes_in_guests(
    guests: GuestService, sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    with sessions.begin() as s:
        for cid in ("A", "B", "C"):
            for i in range(10):
                s.add(
                    Video(
                        id=f"{cid}-{i}",
                        channel_id=cid,
                        title="t",
                        published_at=clock() - timedelta(days=30 + i),
                    )
                )
    feed = FeedService(sessions, FeedSettings(size=20), clock, random.Random(3), guests=guests)
    result = feed.refresh("tab-12345678")
    guest_cards = [c for c in result.cards if c.slot == SLOT_GUEST]
    assert len(result.cards) == 20
    # One guest channel exists (at most once per feed); its second slot goes to a regular video.
    assert len(guest_cards) == 1
    assert guest_cards[0].channel_id == "G1"
    assert guest_cards[0].recommended_by == ("Alpha", "Beta")
    assert all(c.slot != SLOT_GUEST for c in result.cards[:4])
    with sessions() as s:
        pref = s.get(GuestPref, (1, "G1"))
        assert pref is not None
        assert pref.shown_count == 1
    # Opening the guest resets its "skipped" count.
    feed.open_video("tab-12345678", result.feed_id, guest_cards[0].video_id)
    with sessions() as s:
        pref = s.get(GuestPref, (1, "G1"))
        assert pref is not None
        assert pref.shown_count == 0


def test_no_guests_when_share_is_zero(sessions: sessionmaker[Session], clock: FakeClock) -> None:
    _seed(sessions)
    off = GuestService(sessions, GuestSettings(share=0), clock)
    with sessions.begin() as s:
        for i in range(30):
            s.add(Video(id=f"A-{i}", channel_id="A", title="t", published_at=clock()))
    feed = FeedService(sessions, FeedSettings(size=20), clock, random.Random(3), guests=off)
    assert all(c.slot != SLOT_GUEST for c in feed.refresh("tab-12345678").cards)


# --- discovery against a fake API ------------------------------------------------------------

CHANNEL_SECTIONS_URL = f"{fakes.API_BASE}/channelSections"
CHANNELS_URL = f"{fakes.API_BASE}/channels"


@pytest.fixture
def sync(
    google_settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    router: respx.Router,
    clock: FakeClock,
) -> SyncService:
    fakes.mock_token(router, fakes.token_ok(expires_in=10**6))
    store = TokenStore(sessions, Fernet.generate_key().decode(), clock)
    store.save("refresh-1", "s")
    oauth = GoogleOAuth(google_settings.google, google_settings.oauth_redirect_uri, http)
    quota = QuotaTracker(sessions, QuotaSettings(daily_budget=1000), clock)
    yt = YouTubeClient(http, Credentials(oauth, store), quota)
    return SyncService(
        sessions,
        yt,
        RssClient(http),
        SyncSettings(),
        clock,
        GuestService(sessions, GuestSettings(), clock),
    )


def test_discovery_finds_guests_and_downloads_their_videos(
    sync: SyncService, sessions: sessionmaker[Session], router: respx.Router, clock: FakeClock
) -> None:
    with sessions.begin() as s:
        for cid, title in [("UCA", "Alpha"), ("UCB", "Beta")]:
            s.add(Channel(id=cid, title=title, catalog_synced_at=clock()))
            s.add(Subscription(user_id=1, channel_id=cid, active=True))
        s.add(
            Video(
                id="va",
                channel_id="UCA",
                title="t",
                published_at=clock(),
                description="Go watch @GuestGuy and @alpha (that's me)",
            )
        )
        s.add(
            Video(
                id="vb",
                channel_id="UCB",
                title="t",
                published_at=clock(),
                description="collab with @guestguy and @onlyhere, thanks @Alpha",
            )
        )

    def sections(request: httpx.Request) -> httpx.Response:
        if request.url.params["channelId"] == "UCA":
            item = {"contentDetails": {"channels": ["UCFEAT"]}}
            return httpx.Response(200, json={"items": [item]})
        return httpx.Response(200, json={"items": []})

    def channels(request: httpx.Request) -> httpx.Response:
        handle = request.url.params.get("forHandle")
        if handle is not None:
            ids = {"guestguy": "UCGUEST", "alpha": "UCA"}
            return httpx.Response(
                200, json={"items": [{"id": ids[handle]}]} if handle in ids else {}
            )
        assert request.url.params["id"] == "UCGUEST"
        snippet = {"title": "Guest Guy", "thumbnails": {"default": {"url": "https://x/y.jpg"}}}
        return httpx.Response(200, json={"items": [{"id": "UCGUEST", "snippet": snippet}]})

    sections_route = router.get(CHANNEL_SECTIONS_URL).mock(side_effect=sections)
    router.get(CHANNELS_URL).mock(side_effect=channels)
    fakes.mock_playlist(router, "UULFGUEST", ["gv1", "gv2"])
    fakes.mock_videos(router, [fakes.video_item("gv1"), fakes.video_item("gv2")])

    result = sync.discover_guests("test")
    assert result.featured_checked == 2
    # Only handles mentioned by 2 creators are paid for; "@onlyhere" is not.
    assert result.handles_looked_up == 2
    assert result.guests == 1
    assert result.videos_new == 2
    assert result.units == 2 + 2 + 1 + 1 + 1  # sections, handles, details, playlist, videos
    with sessions() as s:
        guest = s.get(Channel, "UCGUEST")
        assert guest is not None
        assert guest.title == "Guest Guy"
        assert guest.guest_videos_at == clock()
        assert guest.catalog_synced_at is None  # not a subscription: no full catalog
        assert s.get(HandleLookup, "onlyhere") is None
        mentions = set(
            s.execute(
                select(ChannelLink.source_channel_id, ChannelLink.target_channel_id).where(
                    ChannelLink.kind == KIND_MENTION
                )
            ).all()
        )
        assert mentions == {("UCA", "UCGUEST"), ("UCB", "UCGUEST"), ("UCB", "UCA")}

    # A second run the same day costs nothing: featured pages, handles and guests are fresh.
    again = sync.discover_guests("test")
    assert again.units == 0
    assert sections_route.call_count == 2
    # A week later the featured pages and the guest's videos are refreshed.
    clock.advance(days=8)
    assert sync.discover_guests("test").featured_checked == 2


def test_guest_discovery_waits_for_catalogs(
    sync: SyncService, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as s:
        s.add(Channel(id="UCA", title="Alpha"))  # catalog not downloaded yet
        s.add(Subscription(user_id=1, channel_id="UCA", active=True))
    assert not sync.guests_due()
    with sessions.begin() as s:
        channel = s.get(Channel, "UCA")
        assert channel is not None
        channel.catalog_synced_at = NOW
    assert sync.guests_due()
    # Guests are extra: they never use the daily quota reserve.
    sync._yt.quota.record("other", 990)
    assert not sync.guests_due()


def test_guest_channel_not_repeated_within_a_session(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    """Regression (real data): a guest recommended by creators that recommend nobody else
    came up in 8 of 30 feeds. Within a session each guest is shown once per round."""
    with sessions.begin() as s:
        for cid in ("A", "B"):
            s.add(Channel(id=cid, title=cid))
            s.add(Subscription(user_id=1, channel_id=cid, active=True))
            for i in range(40):
                s.add(Video(id=f"{cid}-{i}", channel_id=cid, title="t", published_at=NOW))
        for g in ("G1", "G2", "G3"):
            s.add(Channel(id=g, title=g))
            for i in range(10):
                s.add(Video(id=f"{g}-{i}", channel_id=g, title="t", published_at=NOW))
            for src in ("A", "B"):
                s.add(ChannelLink(source_channel_id=src, target_channel_id=g, kind=KIND_MENTION))
    guests = GuestService(sessions, GuestSettings(share=0.1, min_position=0), clock)
    feed = FeedService(sessions, FeedSettings(size=10), clock, random.Random(5), guests=guests)
    seen = []
    for _ in range(3):
        seen += [c.channel_id for c in feed.refresh("tab-12345678").cards if c.slot == SLOT_GUEST]
    assert sorted(seen) == ["G1", "G2", "G3"]
    # All three shown: a new round starts, again without repeats inside the round.
    # (Regression: after the first round the rule stopped applying, so a guest could
    # appear in two feeds in a row.)
    second = []
    for _ in range(3):
        second += [c.channel_id for c in feed.refresh("tab-12345678").cards if c.slot == SLOT_GUEST]
    assert sorted(second) == ["G1", "G2", "G3"]


def test_creator_pointing_at_very_many_channels_has_a_smaller_vote(
    sessions: sessionmaker[Session], clock: FakeClock
) -> None:
    """Regression (real data): a reaction channel pointed at 195 channels (the next one at 46)
    and appeared on 53% of guest cards, mostly as one of only two recommenders."""
    with sessions.begin() as s:
        for cid in ("WIDE", "B", "C"):
            s.add(Channel(id=cid, title=cid))
            s.add(Subscription(user_id=1, channel_id=cid, active=True))
        for i in range(8):  # WIDE points at 8 channels
            s.add(
                ChannelLink(source_channel_id="WIDE", target_channel_id=f"T{i}", kind=KIND_MENTION)
            )
        s.add(ChannelLink(source_channel_id="B", target_channel_id="T0", kind=KIND_MENTION))
        s.add(ChannelLink(source_channel_id="B", target_channel_id="T1", kind=KIND_MENTION))
        s.add(ChannelLink(source_channel_id="C", target_channel_id="T1", kind=KIND_MENTION))
    guests = GuestService(sessions, GuestSettings(wide_creator_links=4), clock)
    scores = {g.channel_id: g.score for g in guests.guests(qualified_only=False)}
    assert scores["T0"] == 1.5  # WIDE (4/8 = 0.5) + B: not enough on its own
    assert scores["T1"] == 2.5  # WIDE + B + C
    assert [g.channel_id for g in guests.guests()] == ["T1"]
    # With a high cap every creator votes 1, as before.
    assert len(GuestService(sessions, GuestSettings(), clock).guests()) == 2


def test_creators_are_drawn_by_their_vote() -> None:
    guests = [_guest("FROM-WIDE", {"WIDE", "X"}), _guest("FROM-B", {"B", "Y"})]
    videos = {g.channel_id: [_gv(f"v-{g.channel_id}", 1, 1)] for g in guests}
    weights = {"WIDE": 0.1, "X": 0.1, "B": 1.0, "Y": 1.0}
    picks = Counter(
        choose_guests(guests, videos, 1, CFG, random.Random(s), NOW, weights)[0].channel_id
        for s in range(2000)
    )
    assert 0.05 < picks["FROM-WIDE"] / 2000 < 0.15
