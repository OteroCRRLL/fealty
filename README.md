# Fealty

[![Latest release](https://img.shields.io/github/v/release/OteroCRRLL/fealty?color=8b3fe0&label=release)](https://github.com/OteroCRRLL/fealty/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/OteroCRRLL/fealty/total?color=8b3fe0)](https://github.com/OteroCRRLL/fealty/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-8b3fe0)](LICENSE)
[![Windows · Docker](https://img.shields.io/badge/runs_on-Windows_·_Docker-555)](#getting-started)

**A loyal player for your YouTube subscriptions: the channels you follow, shuffled fairly,
no Shorts, no algorithm.**

![Fealty in action: connect with Google, a fair feed of your subscriptions, the Newest view and the player](docs/screenshots/demo.webp)

YouTube's home page tends to show the same few big channels, buries smaller creators you
subscribed to, fills the gaps with Shorts and recommendations, and keeps bringing back videos
you already watched. Fealty is a small app that runs on your own computer and builds the feed
the other way round:

- **Your subscriptions.** Synced from your Google account, kept up to date automatically.
- **Fair and random.** Every channel gets its turn, whether it uploads daily or once a month.
  No algorithm picks for you: watched videos drop out, and only what you choose (hide, star,
  "Not interested") changes the feed.
- **New uploads get a share** of every feed (30% by default); older videos still turn up, with
  a small chance for "old gems".
- **No Shorts, ever.** Watched videos and videos you hide never come back.
- **Built-in player** with "continue watching", "watch later", likes and comments (read-only).
- **Newest:** when you'd rather not miss anything, a plain list of every upload from your subscriptions,
  newest first (videos you've seen are dimmed, so you know where you left off).
- **Import your YouTube history** (Google Takeout) so videos you already watched on YouTube never
  show up. The file is read on your PC and not kept; one click undoes it.
- **Filters** by length, new uploads only, or a single channel. Star a channel to boost its new videos.
- **A few guests:** channels you don't follow, but that at least two of your creators recommend
  on their channel page or in their videos. 1 in 10 cards, clearly labelled, never based on what
  you click. Turn them off in Settings → Guests, or dismiss one with "Not interested".
- **Private and free.** Your data stays in a local SQLite file; it uses YouTube's official API
  within the free daily quota.

![The feed](docs/screenshots/showcase-feed.webp)

| Watching a video | Continue watching and watch later | Settings |
|---|---|---|
| ![Video page with comments](docs/screenshots/watch.webp) | ![Shelves below the feed](docs/screenshots/shelves.webp) | ![Settings page](docs/screenshots/settings.webp) |

## Getting started

You need a Google account. Setup takes about 2 minutes: no Google Cloud project needed.

1. **Install (Windows):** open PowerShell, paste this line and press Enter:

   ```
   powershell -ExecutionPolicy Bypass -c "irm https://oterocrrll.github.io/fealty/install.ps1 | iex"
   ```

   It installs [uv](https://docs.astral.sh/uv/) (which brings Python) if needed, downloads Fealty
   into `%USERPROFILE%\Fealty`, creates a **Fealty** desktop shortcut and opens Fealty's
   **Setup page**. Run it again to update: `.env`, `data\` and `logs\` are kept.
   ([The script](docs/install.ps1); options: `FEALTY_INSTALL_DIR`, `FEALTY_INSTALL_REF`.)

   **Linux, macOS or a home server:** use [Docker](docs/docker.md) (`docker compose up -d` in the
   folder of the release zip).

   **By hand** (any system with [uv](https://docs.astral.sh/uv/)): download `fealty.zip` from the
   [latest release](https://github.com/OteroCRRLL/fealty/releases/latest), unzip it, and in that
   folder run `uv sync` and `uv run fealty`, then open http://127.0.0.1:8000. Use the release zip,
   not a `git clone`: only the release includes Fealty's shared Google client (the one-click
   login); a clone needs [your own Google project](docs/setup-google.md).

2. **Connect your Google account:** press **Connect with Google** on the Setup page and allow
   "View your YouTube account" (read only). Google warns that the app isn't verified yet: choose
   **Advanced → Go to Fealty**. Your newest videos show up within a minute; older ones keep
   arriving in the background.

   This uses **Fealty's shared Google project**: your login and data still stay on your PC (there
   is no Fealty server), only YouTube's daily quota is shared, so each PC gets a part of it and
   keeps up to 300 videos per channel. Want your own quota and whole catalogs? Add an **API key**
   of your own on the Setup page (about 5 minutes: it also shows comments). Or skip the shared
   project entirely with your own Google Cloud project ("Advanced" on the Setup page, about 15
   minutes: [docs/setup-google.md](docs/setup-google.md)).

### Desktop shortcut (Windows)

```
powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1
```

This creates a **Fealty** shortcut on the desktop. Double-clicking it:

- starts the app in a minimized window called "Fealty", unless it is already running;
- opens it in Brave, or in the default browser if Brave isn't installed.

Close the "Fealty" window to stop the app.

### Updates

Fealty tells you in the sidebar when a new version is out (it checks GitHub once a day; you can turn
this off in Settings). Press **Update** on the "Status & channels" page: Fealty closes, installs it
and opens again, keeping your data and settings. Only published releases count.

Changes to `config.toml` are replaced by updates: put your own values in `.env` instead (for
example `FEALTY_SERVER__PORT=8001`), or use the Settings page.

### Settings

The **Settings** page changes the main feed options without editing files. Changes are stored in
`data/settings.json` on top of `config.toml`, and "Reset to defaults" removes them.
Everything else is configured in `config.toml`.

## Good to know

- **Login every 7 days** (only with your own Google project): if your project stays in "Testing" mode,
  Google asks you to log in again about once a week. The sidebar tells you when.
- **Quota:** YouTube gives each Google project 10,000 free API units a day. With the shared project
  each PC uses up to 1,000 a day; with your own, up to 8,000 (configurable). Fealty shows what it has
  used, and if the quota runs out it waits for the next day: the feed keeps working meanwhile.
- **Your own API key (optional):** shows the comments of videos and, with the shared project, gives
  your PC its own quota (whole catalogs, no waiting). The Setup page explains it; about 5 minutes.
- **30-day limit:** YouTube's rules let apps keep video details for 30 days at most, so Fealty
  quietly re-reads them in small batches (about 50 units a day). If Fealty can't reach YouTube for
  30 days, it deletes those details and downloads them again when you reconnect.
- **Port 8000 taken?** Fealty runs at `http://127.0.0.1:8000`. If another program already uses that
  port, the installer picks a free one for a new copy (8001, …) and the Setup page shows the right
  address for Google. If it happens later, the desktop shortcut tells you which line to add to `.env`.
- **Docker:** see [docs/docker.md](docs/docker.md), also for running Fealty on a home server and
  logging in from another computer.
- **On your phone:** set a PIN in Settings and follow [docs/phone.md](docs/phone.md) (Tailscale,
  free; the PC stays on with Fealty open).
- Fealty is a personal project, not affiliated with YouTube or Google.

## Develop

Python 3.14, FastAPI, Jinja2, SQLite (SQLAlchemy + Alembic) and plain JavaScript.

```
uv run pytest          # tests (network tests are opt-in)
uv run ruff check .    # lint
uv run ruff format .   # format
```

- Architecture: [docs/architecture.md](docs/architecture.md)
- Plan: [docs/plan.md](docs/plan.md)
- Status and decisions: [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)
- What changed in each version: [CHANGELOG.md](CHANGELOG.md)

## License

[MIT](LICENSE)
