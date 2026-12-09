# Fealty — Architecture

Status: **approved** (2026-12-04)

## 1. Goal

A personal YouTube front-end with a feed the owner controls:

- Built only from the owner's YouTube subscriptions, plus a small, clearly labelled share of "guest" channels for discovery.
- Fair: every subscribed channel gets the same chance, no matter how many videos it has.
- Considers each channel's **whole catalog**, not just recent uploads; older videos weigh less.
- **No behavioural learning.** The feed never changes because of what was watched. It only changes through explicit actions: veto, mark as watched, settings.
- Refreshing gives a genuinely different feed; skipped videos are not shown again **during that session**, and are back the next session.
- Fresh uploads get a boost, without closing the door to the rest of the catalog.
- Plays videos inside the app, with an "Open in YouTube" fallback.
- Runs locally on a Windows PC (Brave) now, on a home mini-PC later. **Running cost: 0 €.**

Out of scope for now: Shorts (excluded entirely), live streams (excluded), topic vetoes, channel groups, multi-user, TV UI. The design keeps the door open for multi-user and server deployment.

## 2. Decisions

| # | Decision | Why |
|---|----------|-----|
| D1 | **Local web app**: a Python server on the PC, used from Brave at `http://localhost` | Only option that is free now *and* moves unchanged to a mini-PC / TV later. Extension or desktop app would lock it to one device. |
| D2 | **Python 3.14 + FastAPI** | Mature, readable, good test tooling. FastAPI gives a small, typed HTTP server. |
| D3 | **SQLite** (single file) via **SQLAlchemy 2 + Alembic** migrations | No database server to install or maintain. Migrations let the schema evolve safely (e.g. adding users later). |
| D4 | **Server-rendered HTML (Jinja2) + a little vanilla JS** (feed loading, YouTube IFrame Player) | Simple frontend with no build step and no third-party scripts. HTMX turned out unnecessary: one `fetch` call loads the feed. Phases 0–6 use a plain, functional look; visual design is its own final phase. |
| D16 | **Started from a desktop shortcut**, not at Windows startup | Owner's preference. |
| D5 | **YouTube Data API v3** with OAuth only (read-only scope, authorization code + PKCE); no API key | Official, free within quota. OAuth (`youtube.readonly`) is needed to read the owner's subscriptions, and the same token works for every other call, so an API key would only be one more secret. One can be added later if the public-subscriptions fallback is ever needed. |
| D6 | **RSS feed of the `UULF` playlist** (`/feeds/videos.xml?playlist_id=UULF…`) to detect new uploads | Free, no quota cost, already without Shorts (the channel feed includes them, see `docs/spikes.md`). API calls are used only for catalog backfill and metadata. |
| D7 | **Uploads-without-Shorts playlist** (`UULF` + channel id suffix) to fetch long-form videos only | Unofficial, but verified in Phase 0 (0 errors in 75 videos, `docs/spikes.md`). It does **not** exclude past live streams (Phase 2, spike 2). The owner accepts them; `had_live_details` is stored in case they should be hidden later. Fallback: `videos.list` duration plus a `/shorts/<id>` redirect check. |
| D8 | **No Google Cloud billing account** | Without billing, the API cannot charge anything. Exceeding quota just fails until the next day. This is the hard 0 € cap. |
| D9 | **Internal quota budget** (default 8,000 of 10,000 units/day), tracked in the DB and shown in the UI | Leaves headroom and makes usage visible. |
| D10 | **Config in `config.toml`, secrets in `.env`** (git-ignored), loaded with pydantic-settings | No magic numbers in code. All tunables (weights, cooldowns, guest share, quota budget) live in one file. |
| D11 | **Structured logs** (JSON lines) to `logs/` with rotation, plus console output | Lets us diagnose problems from data. Every sync, API call (with quota cost), and feed generation is logged. |
| D12 | **pytest + ruff** (lint + format) from day one; external HTTP mocked with **respx** | Tests and lint run before every phase sign-off. Every fixed bug gets a regression test. |
| D13 | **uv** for Python and dependency management | Already installed; fast and reproducible (lockfile). |
| D14 | **Docker** as a second way to run Fealty (phase 9e, 2026-12-09) | For servers, Linux and macOS; the Windows installer stays the simple path. |
| D15 | Git + **private** GitHub repo; small commits; never push without asking | Owner's request. |

## 3. Components

```
Brave ──HTTP──> FastAPI app ──> Feed engine ──> SQLite (fealty.db)
                    │                              ▲
                    └──> Sync jobs (scheduler) ────┘
                             │
                             ├── YouTube Data API (OAuth, quota-metered)
                             └── YouTube RSS (free)
```

- **web/**: routes and templates (feed page, player, settings, channel list, quota meter).
- **sync/**: subscription sync, catalog backfill, RSS polling, guest discovery. Runs on demand and from a small asyncio background loop started with the app (no extra scheduler library needed). One sync at a time; every run is recorded in `sync_run`.
- **youtube/**: thin API client. Every call goes through one place that records quota cost and logs it.
- **feed/**: pure, deterministic-given-a-seed functions that build a feed from DB state. Easy to unit test.
- **db/**: models and Alembic migrations.

## 4. Data model (initial)

- `channel`: id, title, thumbnail, is_subscribed, is_guest, guest_score, guest_sources, guest_banned, uploads_per_month, catalog_synced_at, rss_checked_at.
- `video`: id, channel_id, title, published_at, duration_s, thumbnail, view_count, embeddable.
- `video_state`: video_id, watched_at, watched_source (`app`, `manual`), vetoed_at.
- `impression`: video_id, session_id, shown_at, feed_id, clicked (bool). Used for the per-session "don't repeat" rule.
- `quota_usage`: date, units_used, by_endpoint.
- `oauth_token`: encrypted refresh token (key in `.env`).

Every row that belongs to a person gets a `user_id` from day one (always 1 for now), so multi-user later does not need a rewrite.

## 5. Feed algorithm

Each feed of N videos (default 24) is built like this:

1. **Candidate pool:** all known videos minus watched, vetoed, and those already **shown in this session**.
2. **Slots:** about `guest_share` (default 10%) of the slots go to guests. Up to `fresh_share` (default 30%) go to **fresh videos** (published in the last `fresh_days`, default 7, from subscriptions). The rest are the regular fair draw over subscriptions. If there are fewer fresh videos than fresh slots, the regular draw fills the gap. A fresh video can also win a regular slot.
3. **Pick a channel first, then a video.** Channels are drawn uniformly at random, without repeats inside a feed while possible. This stops big channels from crowding out small ones.
4. **Pick a video within the channel**, weighted by age. The age is measured in *that channel's* upload rhythm:
   `age_in_uploads = videos the channel has published since this one`
   `weight = 0.5 ^ (age_in_uploads / half_life_uploads)`, plus a small floor so old gems can still appear.
   A channel that uploads 3 times a day makes year-old videos rare. A channel that uploads monthly keeps them alive. `half_life_uploads` is in config and can be overridden per channel later.
5. **Shuffle** the final list, keeping guests spread out (never at the top, never two in a row).

**Fresh slots:** fresh videos are drawn channel-first too: the channel's newest unseen video. Two rules keep daily uploaders from taking over (both found with real data in Phase 3, see `docs/spikes.md`, spike 3):
- A channel weighs `1 / n ** fresh_damping` (default 0.5), where `n` is its number of uploads in the window. 1 new upload weighs 1, 9 weigh 1/3.
- A channel gets a fresh slot **at most once per session**, unless boosted.

The owner can mark channels as **boosted** ("I watch their new uploads regularly"). Their weight in the fresh slots is multiplied by `boost_weight` (config, default 3), and they can get a fresh slot on every refresh. Old videos of boosted channels are not affected.

**Session memory on refresh:** every video shown gets an `impression` tagged with a `session_id`. Within the same session, shown videos are excluded from later refreshes. A session is one browser tab: the id lives in the tab's `sessionStorage`, so closing the tab starts a fresh session. This is not a ban: next session, everything is eligible again. If a session runs out of candidates, the oldest impressions of that session are released first.

**Watched:** marked automatically when played in-app past `watched_threshold` (default 70%), or manually ("I already saw this"). Can be undone.

**Veto:** hides a video permanently. Can be undone from a "vetoed" list.

## 6. Guests (discovery)

Goal: useful, coherent, never invasive.

- **Where candidates come from** (cheap, using data we already have):
  1. *Featured channels*: channels your subscriptions list on their own channel page (`channelSections.list`, 1 unit per channel, refreshed weekly).
  2. *Mentions and collaborations*: channels linked or @-mentioned in descriptions of your subscriptions' videos (no API cost).
- **Coherence filter:** a candidate needs **at least 2 independent signals** (e.g. featured by 2 of your channels, or featured by 1 and mentioned by another). This filters out one-off sponsor links. The score is the number of distinct subscribed channels pointing at it.
- **Which video:** from a guest's catalog, prefer its most-viewed, reasonably recent videos. You see its best work, not a random filler.
- **Presentation:** a labelled card ("Guest · recommended by X and Y") with two actions:
  - "Subscribe on YouTube": opens the channel. Once you subscribe, the next sync turns it into a normal channel.
  - "Not interested": that channel never appears as a guest again.
- **Limits:** guest share is configurable (0 turns guests off). A guest channel appears at most once per feed. Guests skipped across many sessions get a lower score.
- **Measured (spike 4):** 50 guests from 36 subscriptions. About 10 of them are brands or sponsors; "Not interested" removes them.
- **Implementation as built (phase 5):**
  - *Signals per creator.* Subscribed channels that feature each other (a main channel and its clips channel) count as one creator.
  - *Votes.* A creator pointing at more than `wide_creator_links` (100) channels, like a reaction channel crediting its sources, gets a vote of `100 / count`. A guest needs 2 votes (spike 4c).
  - *Cost.* Handles are looked up (1 unit) only when mentioned by enough creators, and only once (`handle_lookup`). Discovery runs daily but only re-reads what is older than a week: ~180 units the first time, then about 0.
  - *Guest videos.* Each guest gets its 50 most recent long-form videos (`guest_videos_at`). That is not a full catalog, so subscribing later still downloads everything.
  - *Choosing.* Draw a recommending creator uniformly, then one of its guests (weighted by score, and halved every 5 feeds the guest was shown without being opened). One creator who mentions everybody doesn't fill the guest slots.
  - *Within a session.* Every guest is shown once before any repeats (round after round).
  - *Feed slots.* Guests are picked first. Slots they can't fill go to regular videos.

## 7. Google login (subscription sync)

- One-time setup: create a free Google Cloud project, enable the YouTube Data API, create an OAuth client ("Web application", redirect `http://127.0.0.1:8000/auth/callback`). **No billing account.** Step by step: `docs/setup-google.md`.
- The owner logs in once. The app stores the refresh token encrypted, so it can re-read subscriptions on a schedule (default every 6 h) and on demand.
- **Known risk:** OAuth apps left in "Testing" mode get refresh tokens that expire after 7 days. Plan: set the app to "In production" without verification. That is allowed for personal use (up to 100 users); Google shows an "unverified app" warning at login, which the owner accepts. Only time can confirm it: if Google rejects the refresh token, the app logs `google refresh token rejected` with the token's age in days, and shows a "connect again" button. Fallback: make subscriptions public on YouTube and read them with an API key (no login).
- **Later, on the mini-PC:** Google only allows `http://` redirect URIs for `localhost`/`127.0.0.1`. Logging in from another device will need HTTPS or an SSH tunnel; to be solved in the mini-PC phase.

## 8. Quota estimate (< 100 channels)

| Operation | Cost | Frequency | Est. units |
|---|---|---|---|
| Subscriptions list | 1 per 50 subs | every 6 h | ~10/day |
| Catalog backfill (`playlistItems.list`) | 1 per 50 videos | once per channel | a few hundred, once |
| Video details (`videos.list`) | 1 per 50 videos | once per new video batch | ~same as above |
| New uploads | RSS, 0 | hourly | 0 |
| Featured channels | 1 per channel | weekly | ~100/week |

Measured in Phase 2 (`docs/spikes.md`, spike 2): first full download of 36 channels / 47,630 videos = 1,976 units, ~9 min. Steady state: subscriptions + RSS cost ~4 units/day, plus 1 unit per channel with new uploads.

**Protecting the quota (phase 11.1).** Needed before installs share one Google project:

- **First pass from RSS.** A new channel's latest 15 long-form videos come from its free RSS feed (read 8 at a
  time: the owner's 44 channels in 0.8 s instead of 17 s); their details are fetched 50 at a time *mixing
  channels*, ~1 unit per 3 channels instead of 2 per channel. If a feed fails, that channel falls back to the
  playlist's newest page.
- **Daily reserve** (`quota.reserve_share`, 20%): whole catalogs and guests stop while only the reserve is left,
  so new uploads and the 30-day refresh always have room; the catalog run ends "paused" (not an error) and goes on
  another quota day.
- **Pause when Google says the project's quota is used up** (`quotaExceeded`/`dailyLimitExceeded`, not the
  per-minute `rateLimitExceeded`): no calls until the reset (midnight Pacific) plus a random 0–60 min
  (`quota.resume_jitter_minutes`), so PCs sharing a project don't all retry at once. Kept in memory: a restart
  tries once more.
- **Per-channel cap** (`sync.catalog_max_videos`, 0 = all): keep only the newest N videos; fewer stored videos
  make the download and the 30-day refresh cheaper. Off for your own project; meant for the shared one.

**Fealty's shared Google project (phase 11.2–11.3).** Without a client of your own in `.env`, Fealty uses the
shared "desktop app" client from `shared-client.toml` (git-ignored; added to each release by
`scripts/build_release.py`). Each PC then gets a share of the project's quota (`quota.shared_daily_budget`, 1,000)
and keeps the newest 300 videos per channel (`sync.shared_catalog_max_videos`). That share can be changed for every
copy from `docs/limits.json` on GitHub Pages (`shared_limits.py`, read once a day; never above the copy's own
`daily_budget`; ignored if malformed or below 50). With an API key of your own, every call except
`subscriptions.list` goes through the key, on your key's project: full budget and whole catalogs. When the quota
is used up the sidebar says so, until when, and offers the API key.

## 9. Security & privacy

- Secrets (OAuth client id/secret, token-encryption key) only in `.env`, which is git-ignored. A `.env.example` holds placeholders.
- The server listens on `127.0.0.1` only, until the mini-PC phase adds proper access control.
- No personal data is sent anywhere except Google's own APIs, which the owner logs into.

## YouTube's time limits (`retention.py`)

[YouTube API Services Developer Policies](https://developers.google.com/youtube/terms/developer-policies), read 2026-12-05:

- **III.E.4:** public API data (titles, descriptions, thumbnails, counts) may be stored at most 30 days, then it
  must be refreshed or deleted. No exception for personal use or for ids.
- **III.D.2:** after Disconnect in the app, account data is deleted within 7 days; after revoking from Google's
  settings, within 30 days.

How Fealty complies:

- `video.refreshed_at` and `channel.refreshed_at` (migration 0010) record the last read from YouTube.
- **Refresh job** (`refresh`, every `retention.refresh_interval_hours`): re-reads the oldest videos with
  `videos.list` (50 per unit) and channels past `refresh_after_days` (25). Each run takes at least an even share of the
  catalog (catalog / runs per 25 days), so the cost stays flat: ~11 units per run for ~52,000 videos. A video missing
  from a successful reply is deleted; an error reply deletes nothing. A channel `channels.list` no longer returns is
  deleted with its videos.
- **Purge** (`purge_expired`, at start-up and every scheduler tick, even when disconnected; no network): deletes
  what is older than `max_age_days` (30, the maximum the settings accept). A video in the user's own history
  (`video_state`) keeps a bare row (id only, `available = False`, details blanked) so the history survives; a
  starred or still-referenced channel keeps a bare row too. Expired videos reset their channel's
  `catalog_synced_at`, so the catalog is downloaded again once connected. The subscription list goes when no
  subscriptions sync has succeeded within the limit; channel links and handle lookups expire the same way.
- **Disconnect** deletes the subscription list at once (`forget_account_data`).

## 10. Future (not planned in detail)

More session filters (channel picks, no guests…), channel groups, per-channel tuning UI, Google Takeout history import, TV/projector-friendly UI, multiple users.


## Session filters (phase 6)

Filters are per browser tab, kept in sessionStorage and sent with every feed request. They are never stored on the server, and changing them gives a new feed.

- **Length:** Short (< `short_max_minutes`, 15), Medium (15–40) or Long (> `long_min_minutes`, 40). Videos with an unknown length never match a length filter.
- **Only new:** published in the last `[feed] fresh_days` (7).
- How they apply:
  - Ranks still come from the whole catalog; non-matching videos are only excluded.
  - Replacements (an opened or hidden card) and guest videos respect the filters.
  - When too few videos match, the feed is short and says so. The session is **not** started over, so nothing repeats.
  - **Changing a filter is not a Refresh.** The feed being left is marked `released_at`, and its videos (except the opened ones) can come back in the session. Only a manual Refresh uses up the videos on screen.


## Visual design (phase 7)

- **Theme:** dark. The owner's palette, in order of importance:
  - black `#0a0a0a`: background;
  - violet: the owner's `#b029ff` made a bit greyer (saturation 65%), used lightly. `#a64eda` for glows, borders and the logo; `#7824a8` for buttons; `#c489e6` for links;
  - lime `#b6db00`: rare highlights (NEW, progress, focus, boost star);
  - ice `#e5f0fe`: text.
  All colours are CSS variables at the top of `static/style.css`. Contrast is checked against WCAG: text 17:1, links 7.6:1, button text 7:1.
- **Type:**
  - monospace for the interface ("programmer, clean"): Cascadia Code, shipped with Windows 11, with Consolas as the fallback. No web fonts, so nothing is downloaded from third parties;
  - video titles and descriptions use a sans-serif to stay readable.
- **Logo:**
  - an original abstract emblem: three curved blades turning around the centre (owner's pick, variant D: minimalist, Razer-like shape, not a play button). It is not a copy of Razer's mark;
  - wordmark `fealty_` with a blinking lime cursor;
  - source in `static/logo.svg` and `templates/logo.html`; icons generated by `scripts/make_icon.py`.
- **Layout:** every page extends `templates/base.html`: a header (fold button, logo, page controls) and a left sidebar. The sidebar holds, from top to bottom:
  - the page menu;
  - the session filters (feed page only);
  - the owner's channels: new uploads first, with a lime dot; a star for boosted channels;
  - a status footer: API quota used today, last sync, days left on the Google login, and a warning when Google needs a new login.
  It folds to an icon strip; the choice is kept in `localStorage`. Its data comes from `sidebar()` in `web/app.py`, a template global.
- **Channel filter:** clicking a channel in the sidebar shows only that channel's videos, as a third session filter (`SessionFilters.channel`, `channel=` on `/feed/*`). Like the other filters, switching it on or off releases the feed on screen (`release=`), so no video is used up; only a manual Refresh uses them up. Clicked from another page, the link is `/?channel=<id>`: the feed page first shows the feed on screen, then switches, so that feed is released too.
- **Privacy link:** the sidebar footer links to the public privacy policy and home page (`[about]` in `config.toml`, served by GitHub Pages from `docs/`). YouTube's developer policies ask for the privacy policy to be reachable at all times.
- **Google login days:** while the OAuth app is in Testing mode Google ends the login 7 days after it was given (`[google] testing_token_days`; 0 when the app is published).


## Likes and comments (read-only)

- **Likes and comment count:** stored on `video` (migration 0009). They come free with the catalog download (same `videos.list` call). Opening a video also fetches its current numbers (`/watch/{id}/stats`, 1 unit), so old videos get them when watched. Dislikes are not available from YouTube since 2021.
- **Comments:**
  - fetched when a video page opens (`/watch/{id}/comments`, `/watch/{id}/replies`; 1 unit per page of `[comments] page_size`) and never stored, so they are always current and YouTube's 30-day rule on stored data doesn't apply;
  - read-only: writing comments or liking would need a write permission.
- **Why an API key:** the login's `youtube.readonly` permission can't read comments; Google asks for `youtube.force-ssl`, which can also edit and delete. Comments are public data, so they are read with an optional API key (`FEALTY_GOOGLE__API_KEY`, restricted to the YouTube Data API). It is sent in the `X-Goog-Api-Key` header, never in the URL, so it can't end up in a log. Without a key the page says how to add one (`docs/setup-google.md`, step 7).

## Setup page (`/setup`)

First run opens it (the feed redirects there while Google isn't configured). It saves the Google values in `.env` and checks each step, so nobody edits files or runs commands.

- **Saving:** `setup.update_env_file` replaces or appends `KEY=value` lines, keeps every other line and comment, refuses values that could break the file (spaces, quotes, `#`, newlines) and swaps in a temporary file, so a crash can't leave half a file. The token key is generated if missing or invalid (a login stored with the old key is deleted: it can't be decrypted). Secrets are never shown back; logs get key names only.
- **No restart:** after saving the OAuth client, `reload_google()` reads `.env` again, builds the Google services and starts the scheduler. Every route reads the rebound `google` / `comments` variables. The client can't be changed from the page once set (that would orphan the stored login): edit `.env` and restart.
- **Checks:** client ID and API key formats; redirect URI shown with a Copy button; connection status; "YouTube Data API enabled" from the last subscriptions sync (`accessNotConfigured` / `SERVICE_DISABLED` → link to enable it); "In production" is declared by the user (Google offers no way to read it), which writes `FEALTY_GOOGLE__TESTING_TOKEN_DAYS=0`; the API key is tested with `i18nRegions.list` (1 unit) and Google's reason (`API_KEY_INVALID`, `SERVICE_DISABLED`, `API_KEY_SERVICE_BLOCKED`) becomes a plain message. A refused key is not saved; one that couldn't be tested (no quota, no network) is.
- **Protection:** the page writes secrets, so other websites must not be able to drive it from the browser. Requests must come with this computer's own `Host` (`127.0.0.1`/`localhost` + port; stops DNS rebinding), and every form carries a random token made at startup (stops cross-site form posts).

## Web security (review before the public launch, 2026-12-09)

- **Other websites can't give orders** (CSRF): `is_cross_site` in `web/app.py` refuses requests labelled by the
  browser as coming from another site (`Sec-Fetch-Site`), except top-level GET navigations (links, Google's login
  redirect); older browsers are checked by `Origin` on POSTs. Without it, any page could post a hidden form to
  `127.0.0.1:8000` (disconnect Google, reset settings, spend quota with `<img>` tags).
- **No framing:** `X-Frame-Options: DENY`, `frame-ancestors 'none'` and `nosniff` on every response, so a page
  can't show Fealty in a frame and trick clicks on its token-protected buttons.
- **PIN:** each attempt counts before the slow check (`Lockout.begin_attempt`), so parallel guesses can't slip in.
- **Untrusted files:** the Takeout import reads at most `history_import.max_unzipped_mb` per file (zip bombs) and
  turns absurdly nested JSON into a friendly error; the import's result is kept server-side, never taken from the
  address. `.env` values must match their pattern exactly (`fullmatch`: no trailing newline).
- **Installer:** never falls back to unreleased code when GitHub can't be asked; only uses GitHub's source ZIP
  when a release has no `fealty.zip` (404), and then keeps the installed `shared-client.toml`.
- **Many subscriptions:** one channel failing doesn't stop the catalog download of the others, and the 30-day
  refresh runs while catalogs are still downloading (otherwise, with ~1,000 channels, first videos expired and were
  downloaded again in a loop).
- Known limits: the shared project's per-PC share is enforced by each copy (a modified copy could take more:
  Google Cloud's per-user quota is the server-side cap); the lockout is global and in memory.

## Docker (`Dockerfile`, `compose.yaml`, guide in `docs/docker.md`)

- The image holds the code and dependencies (`uv sync --frozen --no-dev`), runs as a non-root user and never
  contains `.env`, data or logs (`.dockerignore`). A release folder includes `shared-client.toml`, so its image has
  the one-click login.
- Data, logs and `.env` live in named volumes (`FEALTY_ENV_FILE=/app/data/.env`), so new images keep them.
- The app listens on `0.0.0.0` inside the container; Docker's port mapping (`127.0.0.1:8000:8000` by default)
  decides who reaches it. The login's redirect URI uses `127.0.0.1` whenever the host is `0.0.0.0` or `::`.
- "This computer" is decided from the `Host` header, which any device that can reach Fealty may fake. Safe with the
  default port mapping (only this computer reaches it). On a server published to the network,
  `server.local_addresses` lists the trusted home-network addresses and then *only those* count (not `127.0.0.1`);
  `0.0.0.0`/`::` never count. Google returns the browser to `127.0.0.1` on the user's own device, so the Setup page accepts
  that final address pasted (`POST /auth/paste`, setup token required) and finishes the same login.
- `FEALTY_IN_DOCKER` makes the Status page explain updates with `docker compose up -d --build`.

## Installer and updates

- **Installer** (`docs/install.ps1`, served by GitHub Pages): installs uv, downloads the latest release ZIP
  (or `main` while there is none), mirrors it into `%USERPROFILE%\Fealty` with `robocopy /MIR` but never touches
  `.env`, `data\`, `logs\` or `.venv\`, runs `uv sync --frozen --no-dev`, creates the shortcut and starts the app.
  It refuses a folder that isn't Fealty, a Git clone, and a copy that is running (found by process path).
  `config.toml` is replaced on update, so user values belong in `.env` (the start script reads the port there too).
- **Update check** (`updates.py`): `GET api.github.com/repos/<repo>/releases/latest` once per
  `updates.check_interval_hours`, anonymous, generic User-Agent; off with `updates.check` (Settings page). Only
  `vX.Y.Z` tags; pre-releases and drafts are not "latest" for GitHub.
- **Update button** (`POST /updates/install`, Setup-page guards: local Host header + per-run token): only for
  copies with `docs/install.ps1` on Windows and no `.git`. Starts the installer in a new console with
  `FEALTY_INSTALL_WAIT=1` (waits up to 90 s for the app's processes to end, doesn't open a browser, keeps the window
  open on error), then the app exits (`os._exit` after 1.5 s). The "Updating" page polls `/health` until the
  version changes.
- Publishing a release: `docs/releasing.md`.

## Phone access (`remote.py`)

Fealty listens only on `127.0.0.1`. The phone reaches it through `tailscale serve`, which proxies
`https://<pc>.<tailnet>.ts.net` to it inside the owner's tailnet. Tailscale's proxy keeps the phone's
Host and always sets `X-Forwarded-For` / `X-Forwarded-Host` (it overwrites any copy the phone sends),
so a request is **local** only if its Host is one of the PC's own addresses and it carries none of
those headers. The `remote_gate` middleware:

- local → no checks (the PC never needs the PIN);
- remote, `/pin` or `/static/` → allowed (sign-in page, icons, manifest);
- remote without a valid session cookie → HTML GETs go to `/pin?next=…`, anything else gets 401;
- remote, signed in, PC-only path (`/setup`, `/updates/`, `/auth/`, `/remote/`) → 403 "Do this on the PC".

The PIN is a scrypt hash in `.env` (`FEALTY_REMOTE__PIN_HASH`); sessions are rows in `remote_session`
keyed by the SHA-256 of a random cookie, valid `remote.session_days`. Wrong PINs are counted in memory
(`Lockout`). Setting a new PIN or removing it signs every device out.

## Importing the YouTube history (`history_import.py`)

Library → "Import your YouTube history" takes the Google Takeout export: the `.zip` itself or the
`.json`/`.html` inside it (Takeout's default is HTML; names are translated into the account's
language, so inside a zip the history is the file with the most `youtube.com/watch?v=` links). JSON
gives dates (`time`, UTC); HTML only ids. `LibraryService.import_watched` marks the videos Fealty
knows as watched with `watched_source = "import"` (500 ids per query), never touching videos already
watched; `undo_import` clears only those. PC-only (setup token), files over
`history_import.max_file_mb` are refused, and the file is never written to disk. Measured on the
owner's data: a 30,000-entry history (310 KB zip) imported in about 1 s.
