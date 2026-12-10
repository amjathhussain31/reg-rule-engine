---
name: build-step
description: Implement one task from docs/PROGRESS.md end to end in autonomous mode (explain in LEARNING.md, build, verify, review, handoff, push, check CI).
argument-hint: "[task id, e.g. P2.3]"
disable-model-invocation: true
---

Implement task **$ARGUMENTS** from `docs/PROGRESS.md`. Autonomous mode: do not wait for "go" or "push" (see
"How we work" in `CLAUDE.md`, including the short list of things that DO need the owner).

0. **Explain and plan in `docs/LEARNING.md`.** Add an entry for the task: what we are building, why it matters (which
   invariant or gate it serves), the alternatives considered and why each was or was not chosen, and the plan (files,
   interfaces, tests that will prove each acceptance criterion, risks to invariants). Plain words.
1. **Read only what you need.** The task row, the Master Context section it cites (grep `docs/MASTER_CONTEXT.md`
   for the heading; never read the whole file), and the code it touches.
2. **Decisions.** If the task needs a technology, library, dependency, pattern or semantics not already approved, or
   touches a guarded invariant file, run `/decision` and STOP for the owner. Anything smaller: decide, and record the
   decision and its reason in `docs/PROGRESS.md`.
3. **Branch.** Work on the session's branch (web sessions start on a `claude/` branch). It is never pushed; the push
   in step 9 goes to `main`.
4. **Tests first.** Write tests that fail for the right reason, run them, show the failure.
5. **Implement** in small steps; run `make test-fast` after each step.
6. **Verify.** Run `/verify`. For changes under `services/rules`, also `make test`.
7. **Review.** Ask the `invariant-guardian` subagent to review `git diff origin/main`. For security-relevant changes
   (gateway, auth, tokens, deployment, ingestion, storage) also ask `security-reviewer`. Fix findings or explain. A
   High or Critical security finding means STOP and ask the owner.
8. **Teach-back and handoff.** Add 2 teach-back questions with answers to the `docs/LEARNING.md` entry. Run `/handoff`
   so `docs/PROGRESS.md` is part of the same push. Commit with a prefix by area.
9. **Push.** `git push origin HEAD:main` (fast-forward only, never force), only when `make test-fast` and
   `ruff check .` both pass in the same turn. If they fail, fix them; after 3 failed attempts at the same problem,
   stop and ask. If the push is rejected because `main` moved: `git pull --rebase origin main`, rerun the tests, push.
10. **Check CI** for the pushed commit. If it is red, fixing it is the next task. Otherwise start the next unticked
    task in `docs/PROGRESS.md`.

Report: what changed, which tests prove it (with the command output), and anything not run.
