# Working in Claude Code on the web

This repo was first written for terminal Claude Code. This guide covers the differences when you work from
claude.ai/code instead. Rules for Claude live in `CLAUDE.md`; this file explains the why.

## 1. How a web session works

- Each session runs in a **cloud VM** that is created fresh, with this repo cloned on a `claude/...` branch.
  When the session ends (or sits idle), the VM is thrown away. **Only what is pushed survives.**
- Nothing from your own computer is there: no `.venv`, no Docker daemon of yours, no `.env`.
- Claude commits on the session branch (`claude/...`) and, in autonomous mode (since 2026-12-10), pushes straight to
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

## 2. The loop for every task (autonomous mode)

Claude does not wait for "go" or "push". It works through the unticked tasks in `docs/PROGRESS.md` in order.

1. **Explain and plan.** Claude writes the why, the alternatives and the plan into `docs/LEARNING.md` in plain words.
   Read it afterwards; if you disagree, say so and Claude fixes forward.
2. **Build.** Tests first, then code, in small steps with `make test-fast` after each.
3. **Prove.** `/verify` (tests, lint, schema drift, compose lint) and the review agents. Claude shows the real output
   and says "not run" for anything it could not run.
4. **Handoff.** `/handoff` updates `docs/PROGRESS.md` so it travels in the same push as the work. `docs/LEARNING.md`
   gets 2 teach-back questions with answers.
5. **Push to `main`, automatically.** Only if `make test-fast` and `ruff check .` pass in the same turn. If they fail
   Claude fixes them; after 3 failed attempts at one problem it stops and asks you. If `main` moved, Claude runs
   `git pull --rebase origin main`, reruns the tests and pushes again.
6. **Check CI.** A red run is the next task. Your review is afterwards: read the commits, the CI runs and
   `docs/LEARNING.md`. Fix forward, or `git revert`.
7. **End of a phase.** `/gate-review`. GO: Claude tags `phase-N-done` locally and lists the name and full SHA in PROGRESS.md ("Tags for the owner to create on GitHub"); the web proxy blocks tag pushes, so you create them. NO-GO: it fixes what the
   review found, or stops and asks if that needs your decision.
8. **Small decisions** are made by Claude and written to `docs/PROGRESS.md` with the reason.

**Claude stops and asks you only for:** guarded invariant files, a new dependency or non-permissive licence, an
architecture decision or change to D1-D10 / ADR 0001-0003, a High or Critical security finding, secrets, real bank
data or circulars, paid services or GitHub settings, anything irreversible or a test it would have to weaken, a gate
that fails twice for the same reason, and 3 failed attempts at one problem.

When the context is nearly full Claude runs `/handoff` and tells you to start a new session with
"Continue from docs/PROGRESS.md in autonomous mode."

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
