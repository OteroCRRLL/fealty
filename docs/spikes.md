# Technical spikes

## Spike 1 — Separating long-form videos, Shorts and lives (2026-12-04)

**Question.** Can the unofficial per-channel playlists `UULF…` (long-form), `UUSH…` (Shorts) and `UULV…` (lives) be used to keep Shorts and live streams out of the catalog? (Each is the channel id with its `UC` prefix swapped.)

**Method.** `scripts/spike_feeds.py`, run against 5 channels (MKBHD, Veritasium, Kurzgesagt, Linus Tech Tips, Mark Rober). For the latest 15 uploads in each channel's RSS feed (75 videos), it compared playlist membership with an independent check: `https://www.youtube.com/shorts/<id>` returns 200 for a Short and a 303 redirect to `/watch` for any other video. Free endpoints only, no API key.

**Results.**

| Check | Result |
|---|---|
| Short in `UULF` (would leak into the feed) | **0 / 75** |
| Non-Short in `UUSH` | 0 / 75 |
| Long-form video missing from `UULF` | 0 / 75 |
| Overlap `UULF`∩`UUSH`, `UULF`∩`UULV`, `UUSH`∩`UULV` | 0 in all 5 channels |
| Split in the sample | 36 long-form, 39 Shorts |

**Findings.**

1. **`UULF` works as hoped in this sample.** Every Short was outside it, and every long-form video was inside it. → Adopted for catalog backfill (decision D7 stands).
2. **Lives:** `UULV` exists for 3 of the 5 channels and never overlapped with `UULF`. None of the 75 sampled uploads was a live, so "lives are excluded from `UULF`" is consistent with what we saw but **not proven by a positive case**. → Re-check in Phase 2 with the API (`liveStreamingDetails`) over full catalogs.
3. **The channel RSS feed includes Shorts** (39 of 75 here). → For new-upload polling, use the RSS feed of the `UULF` playlist (`feeds/videos.xml?playlist_id=UULF…`), not the channel feed.
4. **An empty playlist answers 404** (e.g. `UULV` for channels that never streamed). → Treat 404 on these feeds as "empty", not as an error.
5. **Pitfall, EU cookie consent:** without a consent cookie, `youtube.com` pages redirect to `consent.youtube.com`. The first run misread all 75 videos as "not a Short" because of this. Fix: send the cookie `SOCS=CAI`, and treat a redirect that isn't to `/watch` as "unknown". (RSS feeds were not affected.)

**Limits.** RSS feeds only list the latest 15 items, so this checks recent uploads only. Phase 2 will measure the same thing over whole catalogs through the API.

## Spike 2 — First full catalog download on real data (2026-12-04)

Owner's account: 36 subscribed channels. One scheduled run of the catalog job (two passes: newest 50 per channel, then full catalogs).

| Metric | Value |
|---|---|
| Duration | 532.8 s (~9 min) |
| Quota | 1,976 units (1,007 `playlistItems.list` + 970 `videos.list`): ~2.07 units per 50 videos, as estimated |
| Videos stored | 47,630 available + 47 unavailable (private/deleted) |
| Per channel | min 27, mean 1,323, max 8,790 videos (the 3 largest: 8,790 / 7,790 / 6,756) |
| Not embeddable | 26 (will use "Open in YouTube") |
| Database size | 69 MB (mostly descriptions, kept for guest discovery) |
| First RSS check afterwards | 36 channels in 13 s, 0 units |

**Findings.**

1. **`UULF` does not exclude past live streams.** 566 videos have `liveStreamingDetails`, and 244 of them last more than 3 hours (clearly stream recordings). The rest can be premieres, which are normal videos that also carry `liveStreamingDetails`. Nothing is currently live or upcoming (`liveBroadcastContent` = `none` for all). → Decision: keep past streams in the catalog (the owner said lives were acceptable), and store `had_live_details` so they can be hidden later if wanted. Spike 1's assumption is corrected here.
2. **Very uneven channel sizes** (27 to 8,790 videos): confirms the need for the channel-first draw in the feed.
3. 246 long-form videos last 60 s or less (trailers, teasers). They come from `UULF`, so they are not Shorts; kept.
4. Quota cost of a full catalog is ~4% of a video count (1 unit per 50 to list + 1 per 50 for details). The daily steady state (RSS + subscriptions) is ~4 units/day plus 1 unit per channel with new uploads.

## Spike 3 — Feed fairness on real data (2026-12-04)

Copy of the owner's database (36 channels, 47,630 videos), default settings, feeds of 24.

- **Speed:** a feed takes ~0.4 s (median of 20; 360–430 ms), including loading all candidates. Good enough; to be optimised only if it becomes noticeable.
- **Problem found:** within one session (20 refreshes), the channels that upload daily (The Wild Project, Asmongold TV, penguinz0) appeared in ~19 of 20 feeds vs 8 for others. They always have unseen fresh videos, so they won a fresh slot on every refresh.
- **Fix:** fresh-slot weight `1 / sqrt(uploads in the window)`, and at most one fresh slot per channel per session (unless boosted).

| 20 refreshes, same session, 10 runs | Before | After |
|---|---|---|
| Most-shown channel (avg) | 19.3 | 17.9 |
| Least-shown channel (avg) | 8.0 | 8.8 |
| Top-3 channels | always the daily uploaders | varies |
| Fresh slots per refresh | ~7 for 8 refreshes, then 2–3 | 7, 7, 4, then 0 (news first, then the catalog) |

The remaining spread matches pure chance: each channel is in a feed with probability 24/36, so ~13.3 ± 2.1 over 20 feeds.

## Spike 4 — Guest candidates from the owner's subscriptions (2026-12-04)

Script: `scripts/spike_guests.py`. Cost: 83 API units (36 channelSections + 43 handle lookups + 2 channel details), 0 €.

| Measure | Value |
|---|---|
| Subscribed channels / with featured channels | 36 / 23 |
| Candidates from featured channels | 52 |
| Candidates from mentions (channel links + resolved @handles) | 518 |
| @handles mentioned by ≥ 2 channels / resolved / already subscribed | 45 / 43 / 4 |
| Candidates by recommending channels 1 / 2 / 3 / 4 / 5+ | 497 / 49 / 5 / 1 / 1 |
| Qualified (≥ 2 signals) | 56 (featured only 2, mentions only 51, both 3) |

Findings:

- **Mentions are the main source** (51 of 56). Featured channels are rarely shared by two subscriptions.
- **Most qualified candidates are real creators** in the owner's niches (gaming, Spanish tech/science creators).
- **Noise, about 10 of 56:** sponsors and brand or game channels (Manscaped with 5 channels, Diablo, World of Warcraft, SEGA, Genshin Impact, Zenless Zone Zero, game ads).
- **"Repetitiveness"** (the share of a channel's videos that mention the candidate) does **not** separate sponsors: every candidate scored ≤ 0.09. The idea is dropped.
- **Signals that are not independent:** sister channels of one creator count twice. For example, DougDoug + DougDougDoug recommend DougDoug Clips, and zanny + too zanny recommend three zanny.
- **One subscription dominates:** Asmongold TV appears in 30 of the 56. Its catalog is very large, so it mentions a lot of channels.

### Spike 4b — Guests as built, on a copy of the real database (2026-12-04)

| Measure | Value |
|---|---|
| First discovery run | 178 units, 45.7 s; 50 guests of 551 candidates; 2,472 guest videos |
| Creator grouping | removed the "sister channel" guests (56 → 50 before dismissals) |
| 30 refreshes in one session (24 cards) | 2 guest cards per feed, never in the first 4 cards |
| Repetition, before the session rule (30 separate sessions) | Manscaped in 8 of 30 feeds, BaityBait in 6 |
| Repetition, after the session rule (one session, 60 refreshes) | refreshes 1–25: 50 distinct; 26–50: 50 distinct; 51–60: 20 distinct |
| Feed generation time | median 0.45–0.65 s (guest choice ~30 ms of it) |

Bug found by this measurement: once every guest had been shown in a session, the
"no repeats" rule stopped applying (one guest in two consecutive feeds). Fixed with
per-session counts (rounds), with a regression test.

### Spike 4c — One creator in half of the guest cards (2026-12-04)

The owner noticed too many guests "recommended by Asmongold TV". Measured on the database copy:

| Measure | Value |
|---|---|
| Non-subscribed channels each creator points at | Asmongold TV 195; next 46, 41, 35…; median 7 |
| Guest cards naming Asmongold (602 shown in trials) | 322 (53%); in 255 of them it is 1 of only 2 recommenders |

Cause: it is a reaction channel. Its descriptions credit the creators it reacts to, which is not a recommendation.

Fix: a creator's vote is `min(1, wide_creator_links / channels it points at)`. Creators are also drawn by their vote when choosing guests. Simulated caps:

| Cap | Guests | Guests with Asmongold | Votes reduced |
|---|---|---|---|
| none (before) | 50 | 30 (60%) | — |
| 100 (chosen) | 25 | 5 (20%) | Asmongold 0.51 |
| 50 | 25 | 5 (20%) | Asmongold 0.26 |
| 40 | 21 | 5 (24%) | also TuxBird and videogamedunkey: no gain |

After the fix (25 refreshes, one session), the most named recommenders on guest cards are TheLazyPeon 24%, The Wild Project 20%, Asmongold TV 20% and Magic The Noah 18%.

### Spike 5 — Session filters on a copy of the real database (2026-12-04)

| Filter | Cards per refresh (6 refreshes, one session) | Lengths in the last feed | Median time per feed |
|---|---|---|---|
| none | 24 ×6 | 9–69 min | 778 ms |
| Short | 24 ×6 | 0–14 min | 842 ms |
| Medium | 24 ×6 | 15–36 min | 676 ms |
| Long | 24 ×6 | 41–326 min | 670 ms |
| Only new | 24, 24, 24, 24, 5, 0 | — | 709 ms |
| Short + only new | 24, 10, 0, 0, 0, 0 | — | 753 ms |

About 100 videos were published in the last 7 days. Feed time has crept up from 0.4 s (spike 3) to about 0.7 s, because the copy's sessions keep growing and guests were added. It is still fine for a click; if it bothers us, profile it in phase 7.
