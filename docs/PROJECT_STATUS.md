# Project status

Single source of truth for resuming work across sessions.

## Current phase

**Phase 0 — Foundations and checks: approved by the owner 2026-12-04**, merged into `main`. Next: Phase 1 (not started). Plan approved 2026-12-04. Repo: private GitHub `origin`.

Phase 0 result: status page at http://127.0.0.1:8000 (`uv run mytube`); 17 tests and ruff pass; spike 1 in `docs/spikes.md` (UULF playlist adopted). Next: Phase 1 (Google connection).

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

## Open questions

- Confirm that an OAuth app "In production" (unverified) avoids the 7-day token expiry (Phase 1).
- ~~Confirm that the `UULF` playlist trick excludes Shorts~~: confirmed in Phase 0 (0/75 errors). Live-stream exclusion still to confirm over full catalogs (Phase 2).
- Session filters: what they should be (later).
- GitHub: private repo created and pushed (2026-12-04). Always ask the owner before each push.
