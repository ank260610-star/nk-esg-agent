# Export ownership integration Implementation Plan

**Goal:** Persist authenticated run ownership into Agent exports without relaxing download authorization; make legacy migration scoped and preview read-only.
**Architecture:** Apply the supplied v2 patch, retain current user-download checks, and share migration validation between preview and apply. Use only synthetic tasks in verification.
**Tech Stack:** Python, FastAPI, SQLite, pytest.
**Spec:** 2026-11-29 export ownership handoff and supplied v2 patch.

## Global Constraints

- Reuse codex and PR #13. Preserve unrelated files.
- No real model calls, no production migration, no deployment/merge in this task.
- Keep trusted gateway authentication and per-user downloads.

## Review Focus

Actual run route must persist the authenticated actor. Bindings must survive reopening and stay task-scoped. Missing owner must always deny download. Migration must reject normal user artifacts, stale/conflicting evidence and changed content; dry-run must not create or modify a source database. Tests must reopen independently.

### Task 1: Apply and harden supplied changes
- [x] Verify patch paths/base and apply.
- [x] Add actual authenticated-run route and independent-reopen coverage with a synthetic SDK.
- [x] Add read-only dry-run, scoped migration, conflict and integrity cases; repair implementation.
- [x] Run ownership, public gateway, contract, budget and full regressions.
- [x] Review full PR diff and document limits; deliver through codex and PR #13 only.
