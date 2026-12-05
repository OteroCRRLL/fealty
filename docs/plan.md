# Fealty — Phased plan

Status: **approved** (2026-12-04)

Each phase ends with something the owner can try, plus a "done" checklist. At the end of every phase, tests and lint must pass (real output shown), and the owner approves before the next phase starts.

## Phase 0 — Foundations and checks

- Project skeleton (uv, FastAPI, SQLAlchemy/Alembic, config.toml, .env loading, JSON logging, pytest, ruff).
- "Hello" page at `http://127.0.0.1:8000` showing app version and config loaded.
- Technical checks, each written up in `docs/spikes.md` with real results:
  - Does the `UULF` playlist return long-form videos only (no Shorts, no lives) for 3–5 sample channels? (Checked through the free RSS feed by `playlist_id`, so no API key is needed yet; Shorts are confirmed with the `/shorts/<id>` URL.)
  - Is the per-channel RSS feed available, and what does it contain?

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

- Feed page with thumbnails: channel-first fair draw, age weighting by channel rhythm, fresh-upload slots, refresh button that doesn't repeat within the session.
- Per-channel "boost new uploads" setting, chosen by the owner for channels they follow closely: their fresh videos get extra weight in the fresh slots.
- Stable feed: leaving the page and coming back shows the same feed; an opened video is replaced in place; only Refresh changes the feed. "Previous / Next" to go back to earlier feeds of the session.
- Tests that check fairness statistically (big channels don't dominate), that fresh videos get their share without taking over, and that refresh does not repeat videos within a session.

**Done when:** the feed shows videos from many different channels; recent uploads show up noticeably more, but old ones still appear; refresh gives a clearly different set; closing the tab and opening a new one makes everything eligible again.

## Phase 4 — Player, watched, veto

- In-app player (YouTube IFrame); "Open in YouTube" button, used automatically when embedding is blocked.
- Auto "watched" past 70% playback; manual "already watched"; veto video; undo for both (list pages).
- "Continue watching": the player saves the playback position every few seconds; videos started but not finished appear in a "Continue watching" row and resume where they were left.
- "Watch later" button to keep a video on purpose.

**Done when:** you can watch videos in the app; watched/vetoed videos stop appearing; undo brings them back; a half-watched video shows in "Continue watching" and resumes at the right second.

## Phase 5 — Guests

- Guest discovery (featured channels + mentions, ≥2 signals), labelled guest cards, "Subscribe on YouTube" and "Not interested".
- Report: how many candidates were found and from which signals, before tuning.

**Done when:** about 1 in 10 cards is a guest, each says who recommends it, "Not interested" removes the channel for good, and guests are never at the top or back to back.

## Phase 6 — Comfort

- Settings page (feed size, guest share, fresh share and days, half-life) that writes to the config.
- Desktop shortcut that starts the app and opens it in Brave.
- First round of session filters, if by then we know what you want.

**Done when:** the settings change the feed without editing files; double-clicking the desktop shortcut opens the app.

## Phase 7 — Visual design

- Design the look of the app (layout, colours, typography, cards, player view, light/dark), agreed with the owner through mock-ups before building.
- Apply it to every page without changing behaviour; the existing tests keep passing.

**Done when:** the owner approves the look in Brave on every page.

## Phase 8 — Likes and comments

- Live views and likes on the video page; read-only comments (top/newest, replies) with an optional API key. Comments are never stored.

**Done when:** approved by the owner (2026-12-05).

## Phase 9 — Usable by others

- **9a. 7-day login:** a public home page and privacy policy (GitHub Pages) that every user can enter in their own Google project, so it can be set to "In production". Tried first on the owner's project; success = still logged in after 8 days without reconnecting.
- **9b. Setup:** a detailed step-by-step guide with screenshots, and in-app checks for each step (client ID, API enabled, redirect URI, API key).
- **9c. YouTube's time limits** (developer policies III.E.4 and III.D.2): video and channel details refreshed before they are 30 days old (an even share every 6 hours, ~1 unit per 50 videos), deleted if that wasn't possible; what YouTube no longer returns is deleted; Disconnect deletes the subscription list. The user's own history keeps bare video ids.
- **9d. One-command installer** (`docs/install.ps1`, served by GitHub Pages): installs uv, downloads the code as a ZIP (no Git), `uv sync --frozen`, desktop shortcut, opens Setup. Re-running updates and keeps `.env`, `data\`, `logs\`. No `.exe`: unsigned executables trigger SmartScreen and antivirus warnings, and signing costs money.
- **9f. Updates** (`updates.py`): daily anonymous check of GitHub's latest release (can be turned off in Settings), sidebar notice, Update button on the Status page that runs the installer in its own window (waits for the app to close, keeps `.env`/`data`/`logs`, restarts it). Only published releases count. Git copies never self-update. How to publish a release: `docs/releasing.md`.
- **9e. Docker (planned, not started).**
  - `Dockerfile` (Python 3.14 + uv), `.dockerignore` (never `.env`, `data/`, `.venv/`), `docker-compose.yml` example: port `127.0.0.1:8000`, `./data` and `./logs` as volumes, `env_file: .env`.
  - Inside the container the app listens on `0.0.0.0` (`FEALTY_SERVER__HOST`); on the PC nothing changes.
  - GitHub Actions builds the image and checks `/health` on every push (no Docker needed on the owner's PC).
  - Publishing the image to ghcr.io: ask the owner first.
  - README "Install with Docker" section.
  - Known limit (not Docker's): Google's login only returns to `https://` or `http://localhost`; from another device (mini-PC + TV) log in once on the mini-PC itself, or use HTTPS/a tunnel.

## Later (to be planned when we get there)

Channel groups, per-channel tuning, Takeout history import, TV/projector UI, multi-user.
