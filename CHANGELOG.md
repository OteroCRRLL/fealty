# Changelog

Every published version of Fealty, newest first. Versions are `MAJOR.MINOR.PATCH`: a new feature
raises the middle number, a fix the last one. Downloads and full notes:
[GitHub Releases](https://github.com/OteroCRRLL/fealty/releases).

## [0.4.1] — 2026-12-09

Security and reliability fixes before the public launch. Updating is recommended for everyone.

### Security
- Other websites can no longer make your browser send orders to Fealty (for example, disconnecting
  Google or spending quota).
- Fealty can't be shown inside a frame on another site.
- The phone PIN can't be guessed faster by sending many attempts at once.
- Importing the YouTube history is protected against malicious files ("zip bombs").

### Fixed
- With hundreds of subscriptions, one channel with an error no longer stops the others from
  downloading.
- Video details are refreshed while catalogs are still downloading, so nothing expires and gets
  downloaded twice.
- The installer stops with a clear message instead of installing unreleased code when GitHub can't
  be reached.

## [0.4.0] — 2026-12-09

Setup in about 2 minutes: press **Connect with Google** and you're done.

### New
- One-click login through Fealty's shared Google project; your own project is still available.
- Your own API key (optional): comments, and your own quota with whole catalogs.
- Docker: `docker compose up -d` for Linux, macOS or a home server, with a way to finish the Google
  login from another computer.
- Import your YouTube watch history (Google Takeout).
- Faster first sync: the newest videos of every channel arrive within a minute.

### Improved
- Fealty keeps a quota reserve for new videos and says until when it's paused.
- Clear message when port 8000 is taken by another program.

## [0.3.0] — 2026-12-05

### New
- **Newest:** every upload from your subscriptions, newest first; seen videos are dimmed.
- **Fealty on your phone** through Tailscale, protected by a PIN, installable as an app.
- Phone-sized interface and sharper thumbnails on high-density screens.

## [0.2.0] — 2026-12-05

The first release.

### New
- Fair, random feed of your subscriptions, with a share for new uploads; no Shorts.
- Built-in player with continue watching, watch later, likes and comments (read-only).
- Filters, starred channels and optional guest channels.
- Setup page, one-command installer and update notices.
- Keeps YouTube data within YouTube's 30-day limit.

[0.4.1]: https://github.com/OteroCRRLL/fealty/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/OteroCRRLL/fealty/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/OteroCRRLL/fealty/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/OteroCRRLL/fealty/releases/tag/v0.2.0
