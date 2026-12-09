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
- **9e. Docker (built 2026-12-09, part of the v0.4.0 release).**
  - `Dockerfile` (Python 3.14 + uv, non-root user, healthcheck), `.dockerignore` (never `.env`, `data/`, `.git/`), `compose.yaml`: port `127.0.0.1:8000`, named volumes `fealty-data` and `fealty-logs` (no file-permission problems on Linux), `.env` inside the data volume (`FEALTY_ENV_FILE`).
  - Inside the container the app listens on `0.0.0.0`; the login still returns to `127.0.0.1` (regression test).
  - Fealty on another computer: `server.local_addresses` (trusted home-network addresses) and pasting Google's final address on the Setup page (`/auth/paste`).
  - The Status page says how to update a Docker copy. Guide: `docs/docker.md`.
  - Not done: building the image in GitHub Actions, publishing it to ghcr.io (ask the owner first).

## Phase 10 — Fealty on the phone (approved by the owner 2026-12-05)

Fealty keeps running on the PC; the iPhone opens it in Safari (or from its home screen). The PC must be on with
Fealty open. Cost 0 €.

- **10a. Private access with Tailscale + PIN.**
  - Tailscale (free personal plan, to be re-checked) on the PC and the iPhone, same account. `tailscale serve`
    publishes `https://<pc>.<tailnet>.ts.net` to the PC's own `127.0.0.1:8000`, only inside the owner's private
    network. Fealty keeps listening on `127.0.0.1`: nothing is opened on the router or to the internet. Never
    `tailscale funnel` (that would make it public): the guide says so in bold.
  - A request whose Host is not the PC's own address counts as **remote** and needs a **PIN**. The PC itself never
    asks for it. No PIN set yet → remote access refused with "set a PIN on the PC first".
  - The PIN is set on the PC (Settings), stored only as a scrypt hash in `.env`. Login page `/pin`; a random,
    long-lived cookie (90 days, HttpOnly, Secure, SameSite=Lax), sessions kept in the database so the PC can list
    them and "sign out all devices". 5 wrong PINs → 15 minutes locked.
  - Stay PC-only: the Setup page, updates, Google connect/disconnect (Google's login can only come back to
    `127.0.0.1` anyway). The phone shows "do this on the PC" there.
- **10b. Phone-sized interface** (today, at 390 px wide: cards, buttons and the player overflow to the right; the
  sidebar takes fixed space; filters can't be reached).
  - The sidebar becomes a drawer (menu button) with channels and filters; one-column feed (two on wide phones);
    player full width; buttons wrap; touch-sized targets; no horizontal scrolling on any page.
  - Checked with screenshots at iPhone sizes (390×844, 430×932) on every page, then by the owner on the real phone.
- **10c. Home-screen app:** web manifest, 180 px icon, theme colour, standalone mode (no Safari bars). External
  links (YouTube, GitHub) open in Safari.
- **10d. Guide and privacy:** `docs/phone.md` step by step (install Tailscale, `tailscale serve`, set the PIN, add to
  home screen, keep the PC from sleeping); privacy policy: data travels encrypted between your own devices through
  Tailscale, a service the user installs.
- Tests: remote requests need the PIN and local ones don't, lockout, session sign-out, PC-only pages refuse remote
  requests, the manifest is served.
- To verify before building: Tailscale's current free plan and how `tailscale serve` enables HTTPS on Windows
  (official docs). Only on the real iPhone: YouTube's embedded player inside a home-screen app (inline play,
  fullscreen).

## Later (to be planned when we get there)

Channel groups, per-channel tuning, Takeout history import, TV/projector UI, multi-user.

## Newest view (approved by the owner 2026-12-05)

Asked on Reddit ("if newly released returns, I'm in"): a plain newest-first list of every upload from the
subscriptions, like YouTube's old Subscriptions tab. `/newest` in the sidebar, pages of 48, a single channel via
`?channel=`. Same rules as the feed (no Shorts, no live/upcoming, no guests, hidden videos left out); watched
videos stay, dimmed with "✓ Seen". The shuffled feed stays the home page. No API quota: it reads the local
catalog. Measured on the owner's data (51,871 videos): the query takes ~0.18 s; an index on `published_at`
didn't help (SQLite still sorts), so none was added.

## Import the YouTube history (built 2026-12-05, waiting for the owner's approval)

Videos already watched on YouTube kept showing in the feed. Library → "Import your YouTube history": the Google
Takeout export (zip, JSON or HTML) marks the videos of your channels as watched, keeping the dates when the file
has them; videos you marked yourself are never changed, and "Undo import" removes only the imported marks. No API
quota, the file is read on the PC and not kept. Videos of channels you subscribe to later are not marked: import
again after the new channel's catalog is synced.

## Phase 11 — Try it in one click (planned with the owner 2026-12-08)

Goal: real users. The 15-minute Google Cloud setup is why almost nobody tried Fealty (Reddit post, a tester asked
to pay for a "free trial", the owner got lost in the steps). Today OAuth is only truly needed for one thing, the
subscription list; everything else is public data.

Chosen: Fealty ships with the owner's own OAuth client ("desktop app" type), so a new user only presses
"Connect with Google". Each install still runs on the user's PC: their data and login never reach the owner; only
the quota is shared (10,000 units/day per Google project). Using your own Google project stays as an advanced
option. Rejected for now: a shared "Fealty Hub" server (quota doesn't scale: 100 users ≈ 6,000 channels ≈ 100k–280k
units to download once and 1,500–4,600 units/day to refresh; costs money; it would see everyone's subscriptions),
a hosted web app (same, plus Google's sensitive-scope verification), scraping (YouTube's terms, fragile).

Measured on the owner's data (43 channels, 49,443 long-form videos; per channel median 384, mean 1,150, max
8,800): first download 2,338 units, then 39–123 units/day. A user with 1,000 subscriptions would need
16,000–46,000 units to start and 250–770/day, hence the caps below.

- **11.0 Checks and decisions.** Owner: a separate Gmail for the Fealty project (its support email is shown to
  every user). Spike: a desktop-type client logs in on any port with PKCE; an unverified app in production lets an
  outside account in (up to 100 users, no 7-day expiry); a published client secret is not disabled. Release
  v0.3.1 (port fix, history import, clearer Setup page).
- **11.1 Protect the quota.** First feed from RSS (free) right after connecting, then the catalog fills in
  gradually; with the shared project: at most N stored videos per channel and a daily unit cap per install; sync
  times spread at random.
- **11.2 "Connect with Google" in one click** with the built-in client; own project as the advanced path
  (existing users notice nothing); any port works (ends the port-8000 problem); privacy policy updated.
- **11.3 Remote cap and messages.** A small config file on GitHub Pages lowers every install's cap if the shared
  quota gets tight (no data collected); clear "shared quota full today" message and the option to paste your own
  API key.
- **11.4 Release and measure.** v0.4.0, a 20-second GIF, a post where users are (not r/SideProjects); record
  downloads, issues and quota used.
- Later, only if needed: Google verification and quota audit (near 100 users; ask the owner before sending
  anything), easy mode with Takeout's `subscriptions.csv` + RSS (no Google login at all), Docker.
