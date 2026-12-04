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
