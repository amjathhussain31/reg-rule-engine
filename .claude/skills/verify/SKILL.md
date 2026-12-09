---
name: verify
description: Run every local check (tests, lint, schema drift, compose lint) and report results honestly. Use before every commit.
allowed-tools: Bash(make test-fast) Bash(make test) Bash(make lint) Bash(make check-schemas) Bash(make compose-lint) Bash(ruff *) Bash(git diff *)
---

Run, in order, and capture each result:
1. `make test-fast`
2. `make lint`
3. `make check-schemas`
4. `make compose-lint`
5. If `git diff --name-only main...HEAD` (or the working tree) touches `services/rules/`, also `make test`.

Report a table: check, command, result (pass, fail, or not run and why), key output line.
Never summarise a failure as a pass. If something could not run here (Docker, Temporal server, CI), say "not run".
