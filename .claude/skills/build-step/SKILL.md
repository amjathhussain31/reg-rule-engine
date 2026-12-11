---
name: build-step
description: Implement one task from docs/PROGRESS.md end to end in FAST BUILD mode (build with tests, make test-fast, push to main).
argument-hint: "[task id, e.g. P2.3]"
disable-model-invocation: true
---

Implement task **$ARGUMENTS** from `docs/PROGRESS.md` in FAST BUILD mode (see "How we work" in `CLAUDE.md`).

1. **Read only what you need**: the task row, the Master Context section it cites (grep `docs/MASTER_CONTEXT.md`;
   never read it whole), and the code it touches.
2. **Decide** design choices yourself within D1-D10 and ADR 0001-0004; one line per decision in `docs/PROGRESS.md`.
   Permissive dependencies (MIT, BSD, Apache-2.0, ISC, PSF) are allowed: record them in `docs/LICENSES.md`.
   Blocked on the owner (secret, real data, paid service, GitHub settings)? Record under "Waiting on the owner", skip.
3. **Build** with tests alongside. No LEARNING.md, no teach-back, no mutation checks, no reviewer agents.
4. **Prove**: `make test-fast` and `ruff check .` once before the push. Red? Fix, never weaken or delete a test.
5. **Tick** the task in `docs/PROGRESS.md` with the command that proved it, commit (prefix by area), and
   `git push origin HEAD:main` (fast-forward only). Do not wait for CI.

Report: what changed and which command proved it; anything not run.
