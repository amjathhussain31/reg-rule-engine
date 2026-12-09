# Regulatory Circular to Live Rule Engine

Workflow-governed hybrid: a durable Temporal workflow, bounded LLM agents behind a policy gateway, a JSON rule
DSL with two independent evaluators, and deterministic gates for everything with consequences. Architecture and
decisions D1-D10: see the design document (section 29 is authoritative).

## Building with Claude Code
Start here: `docs/BUILD_PLAN.md` (how to build it), `docs/PROGRESS.md` (where we are), `CLAUDE.md`
(what every session knows). Run `claude` in the repo root, then `/kickoff`.

## Quick start
```bash
pip install -e ".[dev]"
make test-fast        # ~7 s, 130 tests: unit, semantics, gateway, registry, activities, mutation tests
make test             # ~3 min, 145 tests: adds the 100k-record differential runs and fuzzing
make fuzz SEED=7      # fresh-seed differential fuzzing
make up               # infrastructure stack (needs Docker; not yet run by the author)
```

## What exists after Sprint 1, and how it was verified
| Area | State | Verification |
|---|---|---|
| Rule DSL v1: parser, type checker, limits, canonical JSON + hash | Done | 41 parser/checker tests, 47 schema/hash/semantics tests |
| SQL (DuckDB) compiler + independent Python evaluator | Done | Differential: 11 curated rules x 100,000 records, plus ~1,000 fuzzed rules (4 seeds, in tests) and 800 more on 2 fresh seeds by CLI: **0 disagreements** |
| Harness can detect bugs | Done | 5 mutation tests (3-valued logic, open window bound, effective-date off-by-one, NULL-as-zero, dropped scope) all caught |
| Registry models, grounding check, label join, JSON Schema export | Done | 8 tests; `make check-schemas` |
| Model gateway skeleton (policy, labels, failover, audit, budget) | Done | 24 tests; 3 policy mutations (internal->cloud, lowered label, restricted allowed) all caught |
| Temporal `CaseWorkflow`, activities, workers | Written; activities tested; **workflow NOT executed** | 5 activity tests pass (real DSL + backtest). Workflow imports cleanly in Temporal's sandbox. 3 workflow tests are written but skipped here because the Temporal test server cannot be downloaded offline: **run them locally before relying on the workflow** |
| docker-compose stack, Dockerfile, CI workflow | Written; **never run** | YAML parses; `make compose-lint` checks references. Docker was not available. Image tags are unpinned |
| LangGraph agents, OPA policies, approval tokens, deployment/rollout, console | Not started | Later work packages |

## Deviations from the design document (found while building; the document should be updated)
1. **Division is not in DSL v1.** It needs a defined rounding rule. Arithmetic is `+ - *` only.
2. **Numeric safety limits (new):** `*` needs a literal operand (|literal| <= 100); numeric literals <= 12 digits and
   <= 4 decimals; <= 6 arithmetic operators per expression; data contract |amount| < 1e9. Reason: DuckDB decimals keep a
   fixed 18-digit width and raise on overflow, and Python's default 28-digit decimals could diverge silently.
3. **Reserved/deferred:** tumbling windows, `avg`, `days_between`, calendar-day windows (so `scope.timezone` is
   reserved), regular expressions. `lower`/`upper` are ASCII-only.
4. **Effective periods** are UTC, half-open `[from, to)`, and apply to the triggering row; earlier history still
   counts toward a window.
5. **MinIO and Grafana are AGPL-3.0** (see docs/LICENSES.md).
6. **Temporal in Compose is the dev server (SQLite).** The production topology (temporalio/server + its own
   PostgreSQL) is WP8/WP13 work.
7. **LangGraph is not wired in yet**; the agent activities are stubs until WP7.

## Layout
`services/rules/dsl` DSL core | `services/registry` data contracts | `services/gateway` model gateway |
`services/workflow/temporal` workflows, activities, workers | `data/` synthetic generator | `tests/` |
`tools/` schema export, fuzz CLI, compose lint | `schemas/` generated JSON Schemas | `policies/` routing and (later) OPA
