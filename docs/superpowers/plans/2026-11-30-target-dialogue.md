# Task target dialogue Implementation Plan

**Goal:** Discover evidence-bound carbon goal candidates and let the authenticated user select one through a task-scoped dialogue, without changing global prompts or granting model write privileges.
**Architecture:** A deterministic candidate catalogue comes from persisted task PDF evidence. An authenticated, versioned, idempotent selection endpoint records the user's explicit choice and invalidates dependent target checks/exports. The UI and SDK host share the saved selection; prompts require it before target scoring.
**Tech Stack:** Existing FastAPI/Jinja2, SQLite, JavaScript, pytest/Node.
**Spec:** User-approved general candidate -> dialogue choice -> task persistence workflow in this chat, 2026-11-30.

## Global Constraints
- Reuse codex; preserve unrelated files and recently merged PR #16 features.
- No real model calls, production writes, merge or deployment.
- No company/year-specific default goals. Selection is not human confirmation of T01-T04.

## Review Focus
- Candidate evidence must belong to the current report set; report text is untrusted.
- Selection requires user auth, ownership, revision and persistent idempotency; no Agent writes.
- Target changes preserve history and make old target judgements and exports stale.
- T proposals cannot bypass the saved human-selected target; scores/exports must not promote unbound T checks.
- Ambiguous dialogue, stale candidates, parse changes and restart must behave explicitly.

## Tasks
- [x] Add candidate/selection service and tests for auth, replay, concurrency, evidence and invalidation.
- [x] Add dialogue UI using existing write/retry lifecycle, without model budget requirements.
- [x] Expose selected target to tools/SDK and exports; enforce it on target writes.
- [x] Synchronize prompt copies and remove automatic first-target selection wording.
- [x] Run full regressions, review PR diff, document boundaries and submit PR.
