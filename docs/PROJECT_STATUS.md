# Project status

Single source of truth for resuming work across sessions.

## Current phase

**Phase 1 — Google connection and your channels: code done, waiting for the owner** (branch `phase-1-google`, not merged, not pushed).

- Done: OAuth login (PKCE, encrypted refresh token), subscription sync (manual + every 6 h), quota meter, channel list. 59 tests + ruff pass, all against simulated Google.
- Owner to do: Google Cloud setup (`docs/setup-google.md`), then fill in `.env` (client id/secret; token key already generated) and connect.
- Not yet verified with real Google: the login and sync end to end (needs the owner's credentials).
- Then check the "done" criteria in `docs/plan.md` together.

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
| 2026-12-04 | OAuth only, no API key (one fewer secret). Scheduler = small asyncio loop, not APScheduler. |

## Open questions

- Confirm that an OAuth app "In production" (unverified) avoids the 7-day token expiry. Only time can tell: watch `logs/mytube.log` for `google refresh token rejected` (it includes `token_age_days`).
- Mini-PC: Google allows http redirect URIs only for localhost; remote login will need HTTPS or a tunnel.
- ~~Confirm that the `UULF` playlist trick excludes Shorts~~: confirmed in Phase 0 (0/75 errors). Live-stream exclusion still to confirm over full catalogs (Phase 2).
- Session filters: what they should be (later).
- GitHub: private repo created and pushed (2026-12-04). Always ask the owner before each push.
