---
name: kickoff
description: Start a build session. Reads progress, checks the tree and tests, and proposes the next task. Use at the start of every session.
disable-model-invocation: true
---

## Repository state
!`git status --short | head -20`
!`git log --oneline -5`

## Progress tracker
!`sed -n '1,80p' docs/PROGRESS.md`

## Instructions
1. Run `make test-fast` and report the result in one line. If it fails, the first task is to fix it.
2. State the current phase, the next unchecked task in `## Now`, and its acceptance criteria.
3. List anything blocked on an owner decision (the `## Waiting on the owner` section).
4. Propose a plan for the next task in at most 8 bullets, then STOP and wait for the owner to say go.
   Do not edit files in this skill.
