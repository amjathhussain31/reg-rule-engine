# Regulatory Circular to Live Rule Engine

Bank system: regulatory circular in -> grounded obligations -> mapped to policies -> drafted rule (JSON DSL) ->
backtested -> human-approved -> shadow -> canary -> live, with rollback. Full spec: `docs/MASTER_CONTEXT.md` (100 KB: grep for the section you need, never read it whole).
Build plan: `docs/BUILD_PLAN.md`. Current phase and next task: @docs/PROGRESS.md
Claude Code on the web (cloud VM, branch push): read `docs/WEB_GUIDE.md` first.

## Commands
- `make test-fast` (~10 s, run after every change) · `make test` (~3 min, before every commit that touches `services/rules`)
- `make fuzz SEED=<n>` differential fuzzing · `make lint` · `make check-schemas` · `make compose-lint`
- `make schemas` regenerates `schemas/*.json` from Pydantic models. Never hand-edit `schemas/`.
- `make up` / `make app` start the Docker stack (needs Docker).

## Non-negotiable invariants (never weaken; ask the owner first)
1. No agent or LLM code path holds deployment credentials. Only `services/deployment` can reach rule engines.
2. Every obligation has a verbatim span; `check_grounding` must pass.
3. Full lineage: clause -> obligation -> policy -> rule -> backtest -> approval -> deployment.
4. Production change needs a signed approval bound to the rule hash, from someone other than the requester/author.
5. Backtests reproducible: result pinned to (rule hash, snapshot hash, engine version).
6. Rollback = pointer flip to a previous immutable rule version.
7. Monitoring breach halts rollout automatically; resuming needs a human.
Also: `restricted` data never reaches any model; failover never crosses a data class; adapters return
`UNSUPPORTED` rather than approximate; money is `Decimal`/strings, never float.

## How we work
- Explain the why before coding each task: what we are building, why, and the alternatives considered. The owner
  builds alone and wants to understand every step.
- Plan before coding: use plan mode for anything over ~30 lines; show the plan; wait for approval.
- Tests first or alongside. A feature is done only when an executed test proves it. Never say something works
  unless a command you ran shows it. Say "not run" for anything unverified (Docker, Temporal server, CI).
- DSL semantics changes: use `/dsl-change`. Both evaluators + spec + mutation test + `make test` + fuzz.
- New technology, library, pattern or semantics not in Master Context section 3: use `/decision` and stop
  for owner approval. Do not add dependencies silently.
- Small commits, message prefix by area (`dsl:`, `gateway:`, `workflow:`, ...). Never commit secrets or `.env`.
- Git flow: commit on the session's branch (web sessions start on a `claude/` branch). At the end of each session,
  after `/handoff`, and once `make test-fast` and `ruff check .` have passed (or you have told the owner exactly why
  they cannot), push straight to `main` with `git push origin HEAD:main`, the only push the permissions allow.
  Fast-forward only: never force-push, never delete or rewrite `main`. No PR, and the session branch is not pushed.
  The owner reviews the commits and CI on GitHub afterwards.
- After finishing a task run `/handoff` so `docs/PROGRESS.md` stays the single source of truth.

## Code conventions
Python 3.12, Pydantic v2 with `extra="forbid"`, type hints, ruff (`E F W I UP B`, line 120).
Frozen dataclasses for the DSL AST. Tests assert DSL behaviour against BOTH evaluators via `tests/helpers.fires`.
Large artefacts travel between workflow steps as IDs and hashes, not payloads.
