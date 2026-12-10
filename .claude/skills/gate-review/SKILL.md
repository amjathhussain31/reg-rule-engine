---
name: gate-review
description: Check whether a phase's exit gate in docs/PROGRESS.md is met, with evidence. Use at the end of each phase.
argument-hint: "[phase, e.g. P3]"
disable-model-invocation: true
---

For phase **$ARGUMENTS**: list each exit criterion from `docs/PROGRESS.md`, run the command or test that proves
it, and mark it met, not met, or not verifiable here (with why). Ask the `invariant-guardian` subagent to review
the whole phase diff (`git diff <phase start tag>...HEAD`). Conclude GO or NO-GO.
On GO (autonomous mode), create the tag `phase-<n>-done` and push it with `git push origin phase-<n>-done`. On NO-GO,
fix what was found; if that needs one of the owner's decisions, or a gate fails for the same reason twice, stop and ask.
