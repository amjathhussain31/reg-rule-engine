---
name: build-step
description: Implement one task from docs/PROGRESS.md end to end with the build loop (explain, plan, tests, code, verify, review, commit, push, teach-back).
argument-hint: "[task id, e.g. P2.3]"
disable-model-invocation: true
---

Implement task **$ARGUMENTS** from `docs/PROGRESS.md`.

0. **Explain.** Before any plan or code, tell the owner in plain words: what we are building, why it matters to the
   system (which invariant or gate it serves), and the alternatives considered with why each was or was not chosen.
   The owner builds alone and wants to understand every step.
1. **Read only what you need.** The task row, the Master Context section it cites (grep `docs/MASTER_CONTEXT.md`
   for the heading; never read the whole file), and the code it touches.
2. **Plan.** Write the plan: files to add or change, interfaces, tests that will prove each acceptance criterion,
   risks to invariants. If the task needs a technology, library, pattern or semantics not already approved,
   stop and run `/decision` instead. Wait for the owner's go.
3. **Branch.** Work on the session's branch (web sessions start on a `claude/` branch). It is not pushed; the push
   in step 10 goes to `main`.
4. **Tests first.** Write tests that fail for the right reason, run them, show the failure.
5. **Implement** in small steps; run `make test-fast` after each step.
6. **Verify.** Run `/verify`. For changes under `services/rules`, also `make test`.
7. **Review.** Ask the `invariant-guardian` subagent to review `git diff origin/main` (the unpushed work). For security-relevant
   changes (gateway, auth, tokens, deployment, ingestion) also ask `security-reviewer`. Fix findings or explain.
8. **Commit** with prefix by area. Show the diff summary and test output.
9. **Handoff.** Run `/handoff` so `docs/PROGRESS.md` is part of the same push.
10. **Push.** `git push origin HEAD:main` (fast-forward only, never force; the only push the permissions allow). If
    tests or lint are not green, or the push is rejected, do not work around it: report exactly why.
11. **Teach-back.** Ask the owner 3 questions about what was just built (what it does, why it is built that way, what
    would break if an invariant were violated). Do not answer them yourself; wait for the owner's answers and
    correct any gaps.

Report: what changed, which tests prove it (with the command output), and anything not run.
