---
name: build-step
description: Implement one task from docs/PROGRESS.md end to end with the build loop (plan, tests, code, verify, review, commit).
argument-hint: "[task id, e.g. P2.3]"
disable-model-invocation: true
---

Implement task **$ARGUMENTS** from `docs/PROGRESS.md`.

1. **Read only what you need.** The task row, the Master Context section it cites (grep `docs/MASTER_CONTEXT.md`
   for the heading; never read the whole file), and the code it touches.
2. **Plan.** Write the plan: files to add or change, interfaces, tests that will prove each acceptance criterion,
   risks to invariants. If the task needs a technology, library, pattern or semantics not already approved,
   stop and run `/decision` instead. Wait for the owner's go.
3. **Branch.** `git switch -c <phase>/<task-id>-<slug>`.
4. **Tests first.** Write tests that fail for the right reason, run them, show the failure.
5. **Implement** in small steps; run `make test-fast` after each step.
6. **Verify.** Run `/verify`. For changes under `services/rules`, also `make test`.
7. **Review.** Ask the `invariant-guardian` subagent to review `git diff main...HEAD`. For security-relevant
   changes (gateway, auth, tokens, deployment, ingestion) also ask `security-reviewer`. Fix findings or explain.
8. **Commit** with prefix by area. Show the diff summary and test output. Do not push.
9. **Handoff.** Run `/handoff`.

Report: what changed, which tests prove it (with the command output), and anything not run.
