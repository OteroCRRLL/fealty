# Project status

Single source of truth for resuming work across sessions.

## Current phase

**Planning.** Architecture (`docs/architecture.md`) and plan (`docs/plan.md`) drafted, waiting for the owner's approval. No code yet.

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
| 2026-12-04 | Refresh: skipped videos go into a temporary cooldown, not a ban. |
| 2026-12-04 | Watched = watched in-app + manual "mark as watched". No topic vetoes; per-video veto only. |
| 2026-12-04 | "Open in YouTube" button for non-embeddable videos. |
| 2026-12-04 | Channel groups: not now. Session filters: to be defined by iterating. |
| 2026-12-04 | Git + private GitHub repo. |

## Open questions

- Confirm that an OAuth app "In production" (unverified) avoids the 7-day token expiry (Phase 1).
- Confirm that the `UULF` playlist trick excludes Shorts and lives reliably (Phase 0).
- Session filters: what they should be (later).
- GitHub: `gh` CLI not installed. Decide on installing it or creating the repo on the website (before the first push).
