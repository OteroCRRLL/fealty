# MyTube — Phased plan

Status: **draft, pending approval** (2026-12-04)

Each phase ends with something the owner can try, plus a "done" checklist. At the end of every phase, tests and lint must pass (real output shown), and the owner approves before the next phase starts.

## Phase 0 — Foundations and checks

- Project skeleton (uv, FastAPI, SQLAlchemy/Alembic, config.toml, .env loading, JSON logging, pytest, ruff).
- "Hello" page at `http://127.0.0.1:8000` showing app version and config loaded.
- Technical checks, each written up in `docs/spikes.md` with real results:
  - Does the `UULF` playlist return long-form videos only (no Shorts, no lives) for 3–5 sample channels?
  - Is the RSS feed available and does it match the API?

**Done when:** the page opens in Brave; `pytest` and `ruff` pass; a log file is written; the spike results are documented.

## Phase 1 — Google connection and your channels

- Guided setup of the Google Cloud project (step-by-step instructions in `docs/setup-google.md`).
- "Connect with Google" login. The refresh token is stored encrypted.
- Subscription sync (on demand + every 6 h); channel list page; quota meter.

**Done when:** the channel list matches your YouTube subscriptions. Subscribe to a new channel on YouTube, press "sync", and it appears; unsubscribe, and it disappears. The quota meter shows the units used.

## Phase 2 — Catalogs

- Full catalog backfill per channel (no Shorts, no lives), video details, RSS polling for new uploads.
- Per-channel stats: number of videos, last sync, uploads per month.
- Measure and report: time and quota for the first full sync and for an incremental sync.

**Done when:** each channel shows its video count; a second sync only fetches new videos; real quota/time numbers are reported.

## Phase 3 — The feed

- Feed page with thumbnails: channel-first fair draw, age weighting by channel rhythm, refresh button with cooldown of skipped videos.
- Tests that check fairness statistically (big channels don't dominate) and that refresh does not repeat videos.

**Done when:** the feed shows videos from many different channels; refresh gives a clearly different set; skipped videos come back after the cooldown.

## Phase 4 — Player, watched, veto

- In-app player (YouTube IFrame); "Open in YouTube" button, used automatically when embedding is blocked.
- Auto "watched" past 70% playback; manual "already watched"; veto video; undo for both (list pages).

**Done when:** you can watch videos in the app; watched/vetoed videos stop appearing; undo brings them back.

## Phase 5 — Guests

- Guest discovery (featured channels + mentions, ≥2 signals), labelled guest cards, "Subscribe on YouTube" and "Not interested".
- Report: how many candidates were found and from which signals, before tuning.

**Done when:** about 1 in 10 cards is a guest, each says who recommends it, "Not interested" removes the channel for good, and guests are never at the top or back to back.

## Phase 6 — Comfort

- Settings page (feed size, guest share, cooldown, half-life) that writes to the config.
- Start automatically with Windows.
- First round of session filters, if by then we know what you want.

**Done when:** the settings change the feed without editing files; the app is running after a PC restart.

## Later (to be planned when we get there)

Channel groups, per-channel tuning, Takeout history import, Docker on the mini-PC, TV/projector UI, multi-user.
