# Project status

> The app was called **MyTube** until 2026-12-05; older entries below use that name.

Single source of truth for resuming work across sessions.

## Current phase

**Phase 1 — Google connection and your channels: approved by the owner 2026-12-04**, merged into `main`. Phase 2 (catalogs): approved 2026-12-04 (47,630 videos, 1,976 units, ~9 min; spike 2 in `docs/spikes.md`). Phase 3 (feed): approved 2026-12-04 (fair feed, fresh slots, boost, stable feed with history). Phase 4 (player, watched, veto, watch later, continue watching): approved 2026-12-04 after testing in Brave. Phase 5 (guests): approved 2026-12-04 (with the reaction-channel vote fix, spike 4c). Phase 6 (comfort): approved 2026-12-04. Phase 7 (visual design): approved 2026-12-04. Dark theme with the owner's palette, monospace interface, logo variant D, left sidebar (menu, filters, channel filter, status). Phase 8 (likes and read-only comments): approved 2026-12-05; comments need an API key in `.env`. Repo prepared to go public 2026-12-05 then made public by the owner. Renamed MyTube → **Fealty** on 2026-12-05 (MIT license, README with screenshots, author email replaced by the GitHub no-reply address in the whole history).

Real-world numbers from the owner's account: 35 subscriptions synced in ~0.4 s for 1 quota unit; a new subscription appeared after a manual sync (+1). Unsubscribe (-1) is covered by automated tests; the owner chose not to test it manually. OAuth app is in **Testing** mode (owner added as test user), because publishing requires a home page and a privacy policy URL, so a weekly re-login is expected.

Phase 0 approved 2026-12-04 (status page, logging, config, spike 1 in `docs/spikes.md`).

## Decisions log

| Date | Decision |
|------|----------|
| 2026-12-04 | Single user for now; multi-user and multi-device later (design keeps a `user_id`). |
| 2026-12-04 | Local web app (Python/FastAPI/SQLite) on the PC, used from Brave; mini-PC + TV later. |
| 2026-12-04 | Running cost must be 0 €. No billing account on Google Cloud. |
| 2026-12-04 | Feed sources: own subscriptions (auto-synced via Google login) + guests (coherent, labelled, ~10%, configurable). |
| 2026-12-04 | No Shorts. No live streams (excluded together with Shorts). |
| 2026-12-04 | No behavioural learning; only explicit actions shape the feed. |
| 2026-12-04 | Older videos weigh less, with age measured in each channel's own upload rhythm. |
| 2026-12-04 | Refresh: videos already shown are not repeated within the same session (browser tab); next session they are eligible again. |
| 2026-12-04 | Fresh uploads (last 7 days) get up to 30% of the slots, drawn channel-first; old videos are still eligible. |
| 2026-12-04 | Started from a desktop shortcut, not at Windows startup. |
| 2026-12-04 | Visual design is the last phase (Phase 7); until then a plain, functional UI. |
| 2026-12-04 | Plan approved by the owner. GitHub CLI to be installed. |
| 2026-12-04 | Watched = watched in-app + manual "mark as watched". No topic vetoes; per-video veto only. |
| 2026-12-04 | "Open in YouTube" button for non-embeddable videos. |
| 2026-12-04 | Channel groups: not now. Session filters: to be defined by iterating. |
| 2026-12-04 | Git + private GitHub repo. |
| 2026-12-04 | Per-channel manual "boost new uploads" (Phase 3). |
| 2026-12-04 | Fresh slots: weight 1/sqrt(uploads in the window) and at most one per channel per session (unless boosted), after real-data measurement. |
| 2026-12-04 | Feed is the home page; status/channels page at /status. UI text in English for now. |
| 2026-12-04 | Watched = 70% played in the in-app player or marked manually; watched and hidden videos never appear in the feed; "watch later" videos still can. |
| 2026-12-04 | Guests: signals counted per creator (channels featuring each other = one); brands removed by hand with "Not interested" (no automatic brand filter); each guest shown once per session round. |
| 2026-12-04 | Creators pointing at > 100 channels (reaction channels) get a proportionally smaller vote: guests 50 → 25, Asmongold on guest cards 53% → 20%. |
| 2026-12-04 | Settings page stores changes in `data/settings.json`, applied on top of `config.toml`, live, without a restart. The desktop shortcut runs `.venv\Scripts\mytube.exe` directly (not `uv`) and opens Brave. The icon is teal, not YouTube red (their logo is a trademark). |
| 2026-12-04 | First session filters: length (short/medium/long) and only new. Chosen by the owner from: length, only new, pick channels, no guests. |
| 2026-12-04 | Changing a session filter doesn't use up the videos on screen (owner's request); only Refresh and opening a video do. |
| 2026-12-04 | Design: owner's palette (black, violet a bit greyer, lime, ice), monospace interface (Cascadia/Consolas), an original abstract blade emblem as the logo (Razer-like feel, not a copy). |
| 2026-12-04 | Left sidebar: menu, filters, channel list (click = only that channel, a session filter that uses up nothing) and status (quota, last sync, Google login days). Continue watching goes below the feed. |
| 2026-12-04 | Every commit is pushed to GitHub (standing permission from the owner). |
| 2026-12-04 | OAuth only, no API key (one fewer secret). Scheduler = small asyncio loop, not APScheduler. |
| 2026-12-05 | Comments are read with an API key (optional, `.env`): the read-only login can't read them, and the wider `youtube.force-ssl` permission was rejected. Comments are never stored. |
| 2026-12-05 | Renamed to **Fealty** (one name everywhere; "a loyal player for your YouTube subscriptions" as the tagline), because another known self-hosted project is called MyTube (franklioxygen/MyTube, a downloader). Repo made public by the owner. Earlier the same day: repo stays private for now: the owner built it for personal use, and similar projects exist (YT Zero: chronological subscriptions inbox; franklioxygen/MyTube: a downloader with the same name). If it ever goes public, rename it first. MIT license and GitHub no-reply email already in place. |
| 2026-12-08 | Exception to the secrets rule, approved by the owner: the OAuth client secret of the shared "desktop app" client ships inside Fealty. Google treats desktop-app secrets as not confidential (the app runs on users' PCs); the login stays safe through user consent, the 127.0.0.1 redirect and PKCE. Marked in code and docs as public by design. Everything else (API keys, users' tokens, PIN) stays in `.env`. Rejected: a token server holding the secret (costs money, would see every user's token). |
| 2026-12-09 | The shared client is **not committed**: GitHub's push protection refused it in `config.toml`, even base64-encoded (GitHub decodes it), and would report it to Google, which might disable it for everyone. It lives in git-ignored `shared-client.toml` next to `config.toml`; `scripts/build_release.py` adds it to each release's `fealty.zip`. Chosen by the owner over allowing the secret in GitHub. Copies run from Git have no shared client and use their own project. |
| 2026-12-09 | Launch polish: new terminal-style landing page (`docs/index.html` + `landing.css`; the owner picked mockup 6, mixing mockup 1's structure with mockup 3's look, kept away from YT Zero's layout), demo animation and link preview made from a generic showcase account, CHANGELOG + README badges, release-notes template. Site copy says guests are on by default and avoids "nothing learns from your clicks" (watched videos and guest skips are recorded locally). The sidebar quota shows only from 80% or while paused (Settings → "Always show the quota"). |

## Open questions

- Phase 9b (setup): Setup page at `/setup`, approved by the owner 2026-12-05. Guide option (a): text only, no screenshots of Google Cloud for now.

- Phase 9a (7-day login): GitHub Pages live 2026-12-05 (`https://oterocrrll.github.io/fealty/`, `privacy.html`). Owner set the project to "In production" with those URLs and reconnected on 2026-12-05 11:31 UTC (`FEALTY_GOOGLE__TESTING_TOKEN_DAYS=0` in the owner's `.env`). **Check on or after 2026-12-13**: still connected without a new login (`google refresh token rejected` absent from `logs/fealty.log`)? If yes, change the default `testing_token_days` to 0 and simplify the README note.
- Phase 9c (YouTube's time limits): checked against the primary developer policies on 2026-12-05 (III.E.4: 30 days for public data, no personal-use exception; III.D.2: account data deleted within 7 days of Disconnect). Implemented in `retention.py`, see architecture.md. Approved by the owner 2026-12-05.
- Phase 9d (installer): one-line PowerShell installer at `https://oterocrrll.github.io/fealty/install.ps1`. Tested 2026-12-05 on the owner's PC (PowerShell 5.1, via `iex`): fresh install, update keeping `.env` and `data\`, refusal of a non-Fealty folder, refusal while that copy runs, app opens Setup. Not tested: a PC without uv or Python (uv's own installer and its Python download). Docker moves to 9e. Approved by the owner 2026-12-05.
- Phase 9f (updates): update notice + Update button. Tested 2026-12-05: 319 unit tests; end to end on a copy installed by the one-liner (port 8012 via `.env`): the real `launch_installer` waited for the app to close, updated, and restarted it in 11 s, `.env` kept. Release v0.2.0 published 2026-12-05 (owner's OK). Real button test the same day: a copy of 0.1.0 (commit 4a05ed2) saw v0.2.0, the Update button updated it to 0.2.0 in 15 s, `.env` kept, notice gone. Approved by the owner 2026-12-05.
- Phase 10 (phone), built 2026-12-05: 10b phone-sized interface (drawer sidebar, no horizontal scroll at 375/390/430 px, checked with emulated-iPhone screenshots); 10a PIN access through Tailscale (`remote.py`: a request is local only with the PC's own Host and no proxy headers; Tailscale's `serve` keeps the phone's Host and always sets X-Forwarded-For/-Host, checked in its source `ipn/ipnlocal/serve.go`); 10c home-screen app (manifest, icons); 10d `docs/phone.md` + privacy section. 345 tests. Tested by the owner 2026-12-05 on a real iPhone 14 through `tailscale serve` (PIN, home-screen app, playback): everything works. Approved by the owner 2026-12-05.
- Newest view (`/newest`, uploads newest first) built 2026-12-05 after a Reddit comment; approved by the owner 2026-12-05. Sharper thumbnails on phones (thumbs.js) confirmed working by the owner 2026-12-05.
- Release v0.3.0 published 2026-12-05 (owner's OK): Newest view, phone access with PIN, phone-sized interface, sharper thumbnails.
- Port 8000 taken (reported by a tester on 2026-12-05): `/health` now says `"app": "fealty"`; the desktop shortcut tells Fealty from another program on the port and explains the `.env` fix; the installer picks a free port for a copy not yet connected to Google. Tested on the owner's PC: another program on a port → clear message suggesting the next free one; real installer run (v0.3.0 code, temp folder) with 8000 busy → `.env` got port 8001, a second run kept it, the copy started on 8001 and Setup showed `http://127.0.0.1:8001/auth/callback`. The test install added 1 to v0.3.0's download count.
- **Phase 11 (try it in one click) planned 2026-12-08**, see plan.md: shared built-in OAuth client + quota protections. Phase 11.0 on 2026-12-09: the owner created a separate Gmail and the shared Google Cloud project (published, unverified, desktop-app client, `youtube.readonly` declared, no API key, no billing). Spike: a test copy on port 8031 (no redirect URI registered) logged in with the owner's personal account through the unverified-app warning; the first catalog pass stored 17,405 videos of 29 channels for 758 units in 170 s. Not tested yet: whether GitHub/Google react to the published secret (GitGuardian treats desktop-app secrets as public by design; find out on the first push). The owner chose not to release v0.3.1: the next release bundles the new setup, Docker and the desktop app. Phase 11.1 (protect the quota) built 2026-12-09: RSS first pass, daily reserve, pause until Google's reset with random delay, per-channel cap (off by default); 375 tests. The owner said to go ahead (2026-12-09). Phase 11.2 (Connect with Google in one click) built 2026-12-09: the shared client ships in config.toml (public by design); your own client in .env takes precedence; with the shared project each PC gets 1,000 units/day and keeps 300 videos per channel, the token key is created by itself, the login never expires, the Setup page is one button with "Advanced: use your own Google project"; switching to your own project revokes the shared login. The shared client comes from git-ignored `shared-client.toml`, added to releases by `scripts/build_release.py` (checked with a test build of v0.3.0). Privacy policy updated. 381 tests. Owner: "me parece correcto, continuamos" (2026-12-09); keep the newest-300 cap (the old videos worth it come from channels that upload rarely). Takeout import of subscriptions considered and set aside: it saves ~8 units/day; the catalogs (most of the quota) aren't in any account export. Phase 11.3 built 2026-12-09: your own API key carries public data on the shared project (your quota, whole catalogs), daily share adjustable from `docs/limits.json`, sidebar notice when the quota is used up; 393 tests. Approved ("vale continuamos"). Docker phase (9e) built and checked with real Docker 2026-12-09: image, named volumes, `.env` in the data volume, login return address fixed (0.0.0.0 -> 127.0.0.1, regression test), paste-the-address login for another computer, trusted `local_addresses` (when set, only they count: fixes a faked-Host risk found by the independent review). 404 tests. Released as **v0.4.0** on 2026-12-09 at the owner's request ("sube un release"): README, website, repo description, homepage and topics updated. Pre-launch security review (2 independent agents) 2026-12-09: CSRF from other websites, framing, PIN race, zip
bomb, `.env` newline, installer fallback, one failing channel stopping catalogs, refresh waiting for catalogs: all
fixed with regression tests (417 tests); release 0.4.1 to be confirmed by the owner. Launch planned Tue 2026-12-15
15:00 (Show HN + r/selfhosted), without Google verification ("primero lanzar y ver"). Next (11.4 rest): a GIF/screenshots of the one-click setup, a post where users are, measure installs (`docs/releasing.md`).
- Setup page lists every Google Cloud step with direct links and Copy buttons (2026-12-07; the branding values were only in the guide).
- YouTube history import (Google Takeout) built 2026-12-05; tested with synthetic files (the owner's real export not tried yet): 30,000 entries imported in ~1 s on a copy of the owner's data. Waiting for the owner's approval.
- Install counter: each release carries `fealty.zip` (from `git archive` of the tag); the installer downloads it, so GitHub's `download_count` counts installs and installer updates (see docs/releasing.md). Asset added to v0.2.0 on 2026-12-05; the owner's test install is 1 of the count. No telemetry in the app.
- YouTube policies ask for the privacy policy to be easy to reach at all times: add a "Privacy" link in the app (sidebar footer) once the page is live.

- OAuth app stays in **Testing** (Google requires a home page and privacy policy URL to publish). Option: publish both on GitHub Pages (public; shows the GitHub username) and retry publishing. Unverified whether Google then accepts it. Until then, expect a re-login about every 7 days.
- Rotate the OAuth client secret (it was pasted in a chat on 2026-12-04) and the comments API key (pasted on 2026-12-05); the owner pastes the new ones into `.env` directly.
- If published later: confirm that "In production" (unverified) avoids the 7-day token expiry. Only time can tell: watch `logs/fealty.log` for `google refresh token rejected` (it includes `token_age_days`).
- Mini-PC: Google allows http redirect URIs only for localhost; remote login will need HTTPS or a tunnel.
- ~~Confirm that the `UULF` playlist trick excludes Shorts~~: confirmed in Phase 0 (0/75 errors). Past live streams are NOT excluded (566 found in Phase 2); kept, as the owner accepts lives. Option to hide them later via `had_live_details`.
- Deleted/privated videos: detected when the player reports error 100 (then hidden). Not detected for videos never opened; a periodic re-scan (~2,000 units) remains an option.
- Session filters: what they should be (later).
- Option: make regular slots fairer within a session (prefer channels shown less in this session) instead of pure chance.
- UI language: English for now; ask the owner whether to switch to Spanish (Phase 7 at the latest).
- GitHub: repo created 2026-12-04; every commit is pushed (standing permission). The owner makes it public themselves.
