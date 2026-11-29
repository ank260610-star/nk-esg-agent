# Unknown-usage budget hold Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Stop subsequent SDK and extractor requests when a provider response leaves usage unknown.
**Architecture:** Keep the existing reservation and persist a hold in the shared SQLite ledger. Preserve valid-response settlement and existing exception semantics.
**Tech Stack:** Python, SQLite, pytest.
**Spec:** Existing 10 CNY combined cap, 5 CNY checkpoint, and unknown-usage hold requirements in the 2026-11-27 recovery handoff.

## Global Constraints

- No real model calls; no public model enablement; no original recovery material changes.
- Reuse codex and existing PR #13; preserve unrelated files.

## Review Focus

Missing/null/non-dict usage, incomplete token fields, incomplete SSE, malformed response, and transport timeout must all retain reservations and block subsequent requests; valid complete usage must continue settling normally. Persist the hold across ledger reopening and across roles.

### Task 1: Unknown usage blocks further admissions

**Files:** budget_provider.py and tests/test_budget_provider.py.
**Interfaces:** completion(), ModelBudget.pause()/reserve()/snapshot().

- [x] Add synthetic missing/invalid response and timeout tests asserting reservation retained, zero settled charge, and cross-role admission rejected after reopening the ledger.
- [x] Run focused tests to reproduce the missing pause.
- [x] Pause on provider/parsing exceptions and on absent non-dict usage; preserve the original exception and valid settlement.
- [x] Run budget tests and related recovery tests; review the complete PR diff before any commit/push.

### Task 2: Resumed context admission

- [x] Reproduce the 400KB transport rejection with a persisted-session offline probe.
- [x] Test a 1.1MB request with increased shared reservation, and a request above 2MB rejected before transport.
- [x] Bound input by max(1,000,000, UTF-8 serialized bytes + 65,536); cap wire and serialized bodies at 2,000,000 bytes; preserve checkpoint/cap and pause semantics.
- [x] Run focused and full regression before real retry or PR update.
