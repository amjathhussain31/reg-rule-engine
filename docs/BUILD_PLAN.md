# Build Plan: Regulatory Circular to Live Rule Engine in Claude Code

You build the whole solution yourself with Claude Code. Claude writes most of the code; you decide, approve
and verify. The repository already carries the setup that keeps every session on track: project memory,
guard hooks, build skills and review subagents. Spec: `docs/MASTER_CONTEXT.md`. Live status: `docs/PROGRESS.md`.

## 1. Model decision: cloud-only (P3)

**Cloud-only is both faster to build and the better first production choice**, provided the provider gives you
an enterprise endpoint with zero data retention in a region the bank approves. Recorded as ADR 0001 (revises D5).

| | Cloud-only (one provider, two tiers) | Hybrid (local + cloud) |
|---|---|---|
| Build speed | Fastest: one API key, no GPU, no model server | Slower: GPU host, model server, two model sets to evaluate |
| Quality on hard steps (extraction, rule authoring) | Best available models | Internal-data steps limited by local model quality |
| Operations | Provider runs the models | You patch and monitor model servers |
| Data protection | Internal policies leave the bank network: needs a contracted zero-retention, in-region endpoint | Internal data stays inside |
| Production | Fine where the bank approves the provider | Needed only where a bank forbids external processing |

What stays, because it protects production:
- Every LLM call goes through the gateway; agents never hold the API key.
- Data-class labels on every artefact; raw transactions (`restricted`) never reach any model.
- `private_endpoint: true` is set only after the contract confirms zero retention, no training on your data,
  and an approved region.
- The provider adapter is OpenAI-compatible, so switching provider, adding a second one for critics, or adding a
  local model later is a configuration change plus a parity test, not a rewrite.

Trade-off accepted: the critic uses the other model tier of the same provider, so it is less independent than a
different model family. Deterministic grounding, schema validation and your approval compensate.

Already applied in the repo: `policies/models/routes.yaml` is cloud-only (strong tier for extraction, mapping and
authoring; fast tier for applicability, critics and narrative; `deployment_mode: private_endpoint`), and P3 in
`docs/PROGRESS.md` no longer has a local runtime or GPU task.

## 2. What is set up in the repository

| Piece | Where | What it does |
|---|---|---|
| Project memory | `CLAUDE.md` | Commands, the 7 invariants, how to work, conventions. Loads in every session |
| Progress tracker | `docs/PROGRESS.md` | Phases, tasks, gates, "Now", "Waiting on the owner", session log. Loaded with CLAUDE.md |
| Spec | `docs/MASTER_CONTEXT.md` | Full architecture and specs (searched by section, never loaded whole) |
| Decisions | `docs/adr/` | One file per decision; 0001 is cloud-only models |
| Permissions | `.claude/settings.json` | Tests, lint, git read and commit allowed; the one push `git push origin HEAD:main` allowed, force/delete/`--output` forms denied; Docker up, installs, migrations ask; force-push, `rm -rf`, reading `.env` denied |
| Hook: file guard | `.claude/hooks/guard-files.sh` | Denies edits to `.env`, keys and generated `schemas/`; asks you before edits to invariant-bearing files |
| Hook: formatter | `.claude/hooks/format-python.sh` | ruff format and fix on every edited Python file |
| Hook: stop gate | `.claude/hooks/stop-gate.sh` | If Python changed, runs the fast tests and ruff before Claude may stop; failures send Claude back |
| Hook: session context | `.claude/hooks/session-context.sh` | Prints branch, uncommitted work, last commits and the current task at session start |
| Skills | `.claude/skills/` | `/kickoff`, `/build-step <task>`, `/verify`, `/dsl-change`, `/decision`, `/handoff`, `/gate-review <phase>` |
| Subagents | `.claude/agents/` | `invariant-guardian`, `security-reviewer`, `dsl-semantics`, `test-runner` |

The four hooks were tested against real inputs. The skills and subagents load with valid frontmatter but have
not yet been run inside Claude Code.

## 3. Start today: step by step

On Claude Code on the web, read `docs/WEB_GUIDE.md` first: steps 1, 2 and 4 below describe a terminal setup.

1. **Install prerequisites:** Python 3.12, Git, `jq`, Docker Desktop. On Windows, work inside WSL so the bash hooks run.
2. **Install Claude Code:** `curl -fsSL https://claude.ai/install.sh | bash` (macOS, Linux, WSL) or
   `irm https://claude.ai/install.ps1 | iex` (Windows PowerShell). Open a new terminal; `claude --version`.
3. **Set up the repo:**
   ```bash
   unzip reg-rule-engine-claude-code.zip && cd reg-rule-engine
   python3 -m venv .venv && source .venv/bin/activate
   pip install -e ".[dev]"
   make test-fast            # expect 130 passed, 3 skipped
   git init -b main && git add -A && git commit -m "Sprint 1 baseline + Claude Code setup"
   ```
   Create a private GitHub repository and push (`git remote add origin <url>` then `git push -u origin main`).
4. **Start Claude Code in the repo root:** `claude`. Accept the folder-trust prompt (it enables the project hooks
   and skills). Check them with `/hooks` and by typing `/` to see the skills.
5. **First session (P0), paste these one at a time:**
   - `/kickoff`
   - `Do P0.3: run the three skipped Temporal workflow tests. If any fail, diagnose, fix with tests, and report exactly what ran.`
   - `Do P0.4: run make up, fix anything that fails, pin every image tag to a version you verified, and update docs/LICENSES.md. Show me before changing anything beyond docker-compose.yml.`
   - `Do P0.5: push and check the GitHub Actions run; fix the workflow if it fails.` (Claude pushes to `main` at the end of the session; read the CI run yourself)
   - `/gate-review P0`, then `/handoff`
6. **Every task after that:** `/build-step P1.1`, `/build-step P1.2`, and so on, in the order of `docs/PROGRESS.md`.
7. **Before P3:** `/decision P3.1 cloud LLM provider and its two model tiers`. When you pick one, put the key in
   `.env` as `LLM_API_KEY` yourself. Claude cannot read `.env` (deny rule), and the key never goes in git.

## 4. The build loop (every task)

1. `/build-step P<phase>.<task>`: Claude reads the task, the spec section and the code, then shows a plan.
   For large tasks, press `Shift+Tab` into plan mode first so nothing is edited until you approve.
2. You approve or correct the plan. Check that its tests really prove the acceptance criteria.
3. Claude writes failing tests, then code. The stop gate re-runs the fast tests and lint before Claude can stop.
4. `/verify`. Claude asks `invariant-guardian` (and `security-reviewer` for gateway, auth, tokens, deployment or
   ingestion) to review the diff, and fixes what they find.
5. Approve file-guard prompts only when the change keeps every invariant.
6. Claude commits on the session branch, then pushes `HEAD:main` (fast-forward only) once tests and lint pass. There
   is no PR and the branch itself is not pushed: you review the commits and the CI run on GitHub afterwards.
7. `/handoff` updates `docs/PROGRESS.md`. Then `/clear` before the next unrelated task.

At the end of each phase: `/gate-review P<n>`, and tag `phase-<n>-done` only on GO.

## 5. Build faster

- **Plan mode for anything over ~30 lines.** Catching a wrong plan is cheaper than undoing code.
- **Accept-edits mode for routine work.** On a feature branch with the stop gate on, switch with `Shift+Tab` so
  Claude edits without asking per file; the file guard still asks for invariant files.
- **Run independent tasks in parallel web sessions.** Each session is its own cloud VM on its own `claude/` branch.
  Good pairs: P1 with P2, P3 with P4, P7 with P8. Start both from the latest `main`; the second to push must merge
  `main` into its branch, rerun the tests and push again (never force). Two sessions at most. Details in
  `docs/WEB_GUIDE.md`.
- **Delegate noisy work** to subagents: "use the test-runner subagent to run make test and report only failures".
- **Keep context small:** `/clear` between tasks, `/compact` midway through a long one, and never load
  `docs/MASTER_CONTEXT.md` whole (Claude searches it by section).
- **Resume quickly:** `claude -c` continues the last conversation in the folder; the session-context hook and
  `docs/PROGRESS.md` restore the rest.
- **Batch decisions:** answer the "Waiting on the owner" list in one go so tasks don't stall.

## 6. Phases

Sessions are planning estimates for focused 2 to 3 hour sessions, not commitments. Tasks and exit gates are in
`docs/PROGRESS.md`.

| Phase | Goal | Needs from you first | Est. sessions |
|---|---|---|--:|
| P0 Setup | Repo on GitHub; everything never run has run (Temporal tests, Docker stack, CI) | A machine with Docker and internet | 1-2 |
| P1 Contracts and data | Shared contracts, Postgres + migrations, registry, label store, audit chain | - | 4-5 |
| P2 DSL, backtest, impact | Linter, diff, snapshots, impact reports, guardrails | - | 4-5 |
| P3 Model layer (cloud-only) | Gateway production features; one cloud provider, two tiers | Provider choice and contract check | 2-3 |
| P4 Ingestion and retrieval | Parser, clause tree, hidden text, hybrid retrieval | PDF parser decision; sample circulars | 3-4 |
| P5 Agents | Extractor, applicability, mapper, author, critic, gold set | Sample circulars with expected answers | 6-8 |
| **P6 Walking skeleton** | **Circular in -> shadow deployment on the sandbox engine, end to end** | Approval token format decision | 5-6 |
| P7 Governance and rollout | OPA, Keycloak roles, canary, auto-halt, rollback | Rollout thresholds | 4-5 |
| P8 Console | Reviewer UI end to end | Frontend stack decision | 4-5 |
| P9 Hardening | Injection suite, security review, observability, chaos, A2A/MCP, Drools (if in scope) | Is Drools in release 1? | 5-7 |
| P10 Release | Pinned images, SBOM, evaluation report, demo | - | 2 |

Order follows dependencies: P1 and P2 can run in parallel web sessions; P3 and P4 come before P5; P6 is the first
end-to-end demo. This order stands at full scope.

## 7. Risks of building solo with Claude Code

| Risk | Mitigation |
|---|---|
| Claude claims success that isn't real | Stop-gate hook, `/verify`, evidence rule in CLAUDE.md, you read the test output |
| Invariants eroded by small "harmless" edits | File guard asks you; `invariant-guardian` on every diff |
| No second human reviewer | `invariant-guardian` and `security-reviewer` on every relevant diff; CI on every push; `/gate-review` per phase |
| Context drift between sessions | `docs/PROGRESS.md`, `/handoff`, session-context hook |
| Cloud provider not approved by a target bank | ADR 0001 revisit trigger; hybrid is a config change plus a parity run |
| Scope creep | Phase gates; new technology only via `/decision` |
| Pushing straight to `main` removes PR review | Tests and lint green before the push, `invariant-guardian` on the diff, CI on every push, you read each commit afterwards, `git revert` to undo |
