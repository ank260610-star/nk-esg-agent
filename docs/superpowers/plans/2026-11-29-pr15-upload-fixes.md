# PR15 upload fixes Implementation Plan

**Goal:** Fix the three independently reproduced upload review findings.
**Architecture:** Keep the existing upload/task transaction. Match temporary storage to the 50 MiB limit and serialize upload intake before body buffering; inspect PDF encryption through the parser; preserve uncertain upload requests in the browser.
**Tech Stack:** FastAPI, pdfminer/pdfplumber, JavaScript, Docker, pytest/Node.
**Spec:** PR #15 review of commit 290cb5c, 2026-11-29.

## Global Constraints
- Reuse codex and PR #15; preserve unrelated handoffs.
- No real models, production database changes, deployment or merge.
- Retain 50 MiB/300 pages, ownership and idempotency contracts.

## Review Focus
- Full-size uploads must fit the actual read-only container and temporary filesystem.
- Concurrent bodies must not exhaust that temporary filesystem; busy requests retry with the same key.
- Empty-password encrypted PDFs with a trailer beyond 4096 bytes must be rejected.
- Invalid successful responses must retain the original body and key.

## Execution
- [x] Add regressions and confirm failures for encryption and incomplete responses.
- [x] Fix parser encryption detection, intake admission, tmpfs and retry classification.
- [x] Verify 40/50 MiB PDFs and concurrent intake in an isolated container.
- [x] Run full Python/Node checks, review complete PR diff and update documentation; deliver via PR #15.
