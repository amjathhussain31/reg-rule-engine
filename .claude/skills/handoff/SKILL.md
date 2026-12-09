---
name: handoff
description: End-of-task or end-of-session handoff. Updates docs/PROGRESS.md so the next session continues without re-explaining.
disable-model-invocation: true
---

!`git log --oneline -8`
!`git status --short | head -20`

Update `docs/PROGRESS.md`:
1. Tick finished tasks and add the evidence (test command and result) next to each.
2. Move the next task into `## Now` with its acceptance criteria.
3. Add new findings, deviations from the Master Context, and anything unrun or unverified to `## Notes`.
4. Add open questions to `## Waiting on the owner`.
5. Append one line to `## Session log`: date, what was done, test result.
Keep it short. Show the diff of PROGRESS.md. Commit it with prefix `docs:`.
