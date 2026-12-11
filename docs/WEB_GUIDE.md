# Working in Claude Code on the web

This repo was first written for terminal Claude Code. This guide covers the differences when you work from
claude.ai/code instead. Rules for Claude live in `CLAUDE.md`; this file explains the why.

## 1. How a web session works

- Each session runs in a **cloud VM** that is created fresh, with this repo cloned on a `claude/...` branch.
  When the session ends (or sits idle), the VM is thrown away. **Only what is pushed survives.**
- Nothing from your own computer is there: no `.venv`, no Docker daemon of yours, no `.env`.
- Claude commits on the session branch (`claude/...`) and, in FAST BUILD mode (since 2026-12-11), pushes straight to
  `main` after every task with `git push origin HEAD:main` (fast-forward only, never force). The branch itself is not
  pushed. There is no PR. The environment's own Stop hook nags about unpushed commits on the session branch; that
  message is not a reason to push the branch.
- `.claude/settings.json` allows `git push origin HEAD:main` (a `phase-*-done` tag push is also allowed by settings but the web proxy returns 403 for it)
  (phase tags); anything else prompts you.
  Denied outright: force flags in any position, `--delete`/`-d`, `:refspec`, `+refspec`, `--all`, `--mirror`, and
  `git diff|log|show --output=` (it could overwrite a guarded file). These are text patterns, not a wall: for
  example `git -C . push ...` only prompts. Tested with `--dry-run` probes through the real permission check.
  Gotcha: a rule ending in `:*` does not match as written (use `:**`).
- The real wall is the GitHub ruleset on `main` (no deletion, no force-push) that the owner set up.
- Hooks (`.claude/hooks/`) and the file guard are written for terminal use. Whether they all fire in a web
  session has not been confirmed. Do not rely on them alone; read the test output yourself.

## 2. The loop for every task (FAST BUILD mode, since 2026-12-11)

Claude builds every remaining task in `docs/PROGRESS.md`, then the integration, in order, without waiting for you.

1. **Build** with tests alongside. No LEARNING.md entries, teach-back, plans for approval, mutation checks or per-task
   reviewer agents.
2. **Prove**: `make test-fast` (and `ruff check .`) once before each push. A red run is never pushed; tests are never
   weakened or deleted.
3. **Push to `main`** after each task (`git push origin HEAD:main`, fast-forward only). CI is checked at the start of
   each phase; a red run is fixed first.
4. **Decisions** within D1-D10 / ADR 0001-0004 are Claude's, one line each in `docs/PROGRESS.md`. Permissive
   dependencies (MIT, BSD, Apache-2.0, ISC, PSF) are added and recorded in `docs/LICENSES.md`; never AGPL, GPL, SSPL.
5. **Blocked on you** (secrets, real data, paid services, GitHub settings): recorded under "Waiting on the owner",
   skipped, and Claude continues.
6. **End of a phase**: `/handoff`; tags recorded in PROGRESS.md (the proxy blocks tag pushes, so you create them).
7. **End of the build**: full `make test`, fuzz and differential tests, one `invariant-guardian` and one
   `security-reviewer` pass over everything, and fixes.

Claude stops and asks only for something irreversible. When the context is nearly full it pushes, updates
PROGRESS.md and tells you to "start a new session with the FAST BUILD prompt".

## 3. Two sessions at once

You can run two web sessions side by side on different phases. Each gets its own VM and its own `claude/` branch.

- Safe pairs, from the build plan: P1 with P2, P3 with P4, P7 with P8. Never run two tasks where one needs the
  other's output.
- Start each session from the latest `main`.
- Hot spots that both sessions touch: `docs/PROGRESS.md` (every handoff edits it) and generated `schemas/`.
- The session that pushes second will find `main` has moved and its push is refused (force-push is denied, on
  purpose). Claude then runs `git pull --rebase origin main`, resolves conflicts, reruns `make test-fast` and
  pushes again. Do not tell it to force-push.
- More than two sessions at once costs more in conflict fixing than it saves.

## 4. What the VM probably cannot do

Observed in a web session of this repo, or likely from how the VM works:

- **Docker.** The `docker` client was installed but no Docker daemon appeared to be reachable. Treat `make up`,
  `make app` and tasks P0.4 and anything needing the compose stack as "not run" here. Run them on your own
  computer.
- **Temporal test server.** The 3 workflow tests download it on first use. If the VM's network allowlist blocks
  the download, they skip. A skip is not a pass.
- **Dependencies.** A fresh VM had no packages installed (`duckdb` missing, so `make test-fast` failed at
  collection). The Stop hook runs `python3 -m pytest` and would block any Python task until they are installed.
  Fix once: ask Claude to propose an environment setup script (`pip install -e ".[dev]"`); you approve it in the
  environment settings.
- **Python version.** The VM default was 3.13; the project targets 3.12 (`python3.12` exists).
- **Real LLM calls (P3.4).** Need the provider's host on the environment's network allowlist and a key (section 5).
- **No GPU.** Not needed: ADR 0001 made the model layer cloud-only.

## 5. Secrets

Never put a secret in the repo, in a chat message, in `.env.example`, or in a commit message.

- **First choice: Network secrets** ("API credentials") in the environment settings. The VM's proxy adds the key
  to requests for that host, so commands in the session never see the value.
- **Fallback: an environment variable** in the same settings. Anyone who uses that environment, and every
  command in a session (including Claude's), can read it. The `Read(./.env)` deny rule does **not** protect it.
- A key for Anthropic's own API can only be an environment variable (Network secrets do not work for it).
- **Never put deployment credentials in this environment.** Invariant 1: no agent or LLM code path holds them.
  Only `services/deployment`, in its own zone, ever does.
- A new session picks up changes to the environment settings; a running one may not.
- You type secrets into the settings page yourself. Claude never asks you to paste one into chat.

## 6. Pushing straight to `main`, automatically: what you give up

Pushing to `main` with no PR and no approval step means no second look before code lands. Mitigations in this repo: tests and lint
must pass first (same turn), `invariant-guardian` reviews the diff before the push, CI runs on every push, and nothing here
deploys on push. The owner's GitHub ruleset on `main` blocks deletion and force-pushes (it still allows
direct pushes; Claude cannot read it to confirm). The CI workflow's first run (2026-12-09) failed at `pip install` and was fixed; after every push, read
the CI run.
