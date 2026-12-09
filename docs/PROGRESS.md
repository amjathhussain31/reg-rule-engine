# Build Progress

Single source of truth for "where are we". Updated by `/handoff` at the end of every task.
Plan and build guide: `docs/BUILD_PLAN.md`. Spec: `docs/MASTER_CONTEXT.md` (section numbers below refer to it).
Evidence rule: a task is ticked only with the command that proved it.

## Now
- **Phase:** P0 Setup
- **Next task:** P0.1 Push the repo to a private GitHub repository
- **Acceptance:** repo exists and the first push succeeded

## Waiting on the owner
- Two or three real sample circulars and the target regulator (needed by P4, P5)
- Which cloud LLM provider, with a zero-retention enterprise endpoint in an approved region? (P3.1)

## Phases and tasks

### P0 Setup (exit gate: everything that was never run has run)
- [ ] P0.1 Push repo to a private GitHub repository
- [ ] P0.2 Local setup: virtualenv, `pip install -e ".[dev]"`, `make test-fast` green (130 passed, 3 skipped)
- [x] P0.3 Run the 3 skipped Temporal workflow tests on a machine with internet (Temporal test server download).
  Evidence (2026-12-09, web VM, Python 3.12.3, temporalio 1.38.0):
  `python -m pytest tests/integration/test_workflow.py -k "happy_path or self_approval or not_applicable"`
  -> 3 passed in 3.12s. First attempt skipped: the proxy returned 403 for `temporal.download`; fixed by adding
  that host to the allowlist of the personal environment `reg-rule-engine`.
- [ ] P0.4 `make up` on a machine with Docker; fix and pin image tags; record versions and licences in docs/LICENSES.md
- [ ] P0.5 First CI run on GitHub green; fix the workflow file if needed
- **Gate:** 148 tests pass including the 3 workflow tests; stack healthy; CI green

### P1 Contracts and data layer (spec 12, 27)
- [ ] P1.1 `services/contracts`: ids, errors, shared models, protocols (27.1 to 27.6), with fakes
- [ ] P1.2 PostgreSQL schema + Alembic migrations for section 12 tables
- [ ] P1.3 Postgres `Registry` (put/get, immutable rule versions, lineage query)
- [ ] P1.4 Postgres label store wired into the gateway (replaces in-memory)
- [ ] P1.5 Hash-chained audit log + verifier
- **Gate:** lineage query clause -> deployment works on test data; tamper test fails verification; contract tests pass for fakes and real

### P2 DSL completion, backtest and impact (spec 6, 5.4)
- [ ] P2.1 Linter: overlap, shadowing, unreachable, unbounded window (positive and negative tests)
- [ ] P2.2 `RuleService.diff` and conflict analysis against existing rules
- [ ] P2.3 Snapshot store: Parquet, masking, snapshot hash
- [ ] P2.4 Backtest service: `ImpactReport` with delta vs current rule, segments, masked samples, result hash
- [ ] P2.5 Guardrail flags and `UNBACKTESTABLE` from `required_fields`
- **Gate:** hash-identical reruns; known ground truth on seeded data; fuzz still zero disagreements

### P3 Model layer, cloud-only (spec 9, ADR 0001) - needs the provider choice
- [ ] P3.1 `/decision`: cloud provider and its two model tiers; confirm zero data retention and region in the contract
- [ ] P3.2 Gateway: response cache (partitioned by data class), retry with jitter, circuit breaker, health probes
- [ ] P3.3 `GatewayClient` for agents; error mapping to the 27.4 taxonomy
- [ ] P3.4 Wire the cloud provider end to end (real calls for both tiers); key only in `.env`
- [ ] P3.5 OpenTelemetry metrics and traces on the gateway
- [ ] P3.6 Parity harness skeleton (runs a task set against each model, writes a report)
- **Gate:** existing 24 policy tests green plus new mutation tests; real calls on both tiers audited; restricted data still denied

### P4 Ingestion and retrieval (spec 4.4, 7) - needs sample circulars
- [ ] P4.1 `/decision`: PDF parser (pdfplumber/pdfminer.six MIT vs PyMuPDF AGPL)
- [ ] P4.2 Parser + clause tree with offsets; HTML input
- [ ] P4.3 Hidden-text detection; cross-reference and amendment resolution
- [ ] P4.4 Local embeddings + hybrid retrieval (pgvector + full text) over policies and rules
- **Gate:** sample circulars parse; hidden-text sample flagged; retrieval recall@k measured

### P5 Agents (spec 7) - LangGraph inside Temporal activities
- [ ] P5.1 Gold set v1 (sample circulars, expected obligations, applicability, expected rule behaviour)
- [ ] P5.2 Obligation extractor with grounding and repair loop
- [ ] P5.3 Applicability agent (deterministic pre-filter + LLM)
- [ ] P5.4 Policy mapper
- [ ] P5.5 Rule author with compiler-in-the-loop (`RuleService.validate`)
- [ ] P5.6 Critic on a different model family; evaluation report
- **Gate:** grounding 100%; recall/precision and compile-rate measured against section 1.4 targets

### P6 Walking skeleton end to end (demo milestone)
- [ ] P6.1 `CaseWorkflow` on real activities, passing IDs not payloads
- [ ] P6.2 API service: submit circular, case status, obligations, impact, decision (section 13.1 subset)
- [ ] P6.3 Evidence pack builder
- [ ] P6.4 `/decision` then build: approval token (Ed25519, bound to rule hash, single use)
- [ ] P6.5 Sandbox rule engine + adapter (conformance kit)
- [ ] P6.6 Deployment service on the `deploy` queue only; publish to shadow
- **Gate:** one scripted run: circular in -> obligations -> rule -> backtest -> approval -> shadow, all audited

### P7 Governance and rollout (spec 8.4, 10)
- [ ] P7.1 OPA policies (maker-checker, risk tiers, prod gates, route validation) with `opa test`
- [ ] P7.2 Keycloak realm and roles; API enforces them
- [ ] P7.3 `RolloutWorkflow`: canary stages, monitors, auto-halt, rollback, resume signal
- **Gate:** breach scenario halts and rolls back automatically; self-approval denied; deploy without token rejected

### P8 Approval console
- [ ] P8.1 `/decision`: frontend stack (React + TypeScript proposed)
- [ ] P8.2 Review queue, case view, lineage, evidence pack, impact charts, diff
- [ ] P8.3 Approve/reject with token flow; halt and rollback controls
- **Gate:** a reviewer completes a case end to end in the browser

### P9 Hardening
- [ ] P9.1 Prompt-injection and leakage suite in CI
- [ ] P9.2 Security review of the whole system (`security-reviewer` + human)
- [ ] P9.3 Dashboards, alerts, runbooks
- [ ] P9.4 Load and chaos tests; backup and restore drill
- [ ] P9.5 A2A facade and read-only MCP
- [ ] P9.6 Drools adapter + conformance suite (if in release 1)
- **Gate:** the 9 critical scenarios of section 16.3 automated and passing

### P10 Release
- [ ] P10.1 Pin images, SBOM, licence ledger final
- [ ] P10.2 Final evaluation report and demo script
- [ ] P10.3 Master Context updated to match the code
- **Gate:** release candidate tagged; demo rehearsed

## Done
- P0.3 (2026-12-09): the 3 Temporal workflow tests ran and passed (evidence on the P0.3 line above).
- Sprint 1 (before this plan): DSL core, both evaluators, differential and mutation tests, registry models,
  gateway skeleton, Temporal workflow written (unrun). Evidence: `make test` 145 passed, 3 skipped.

## Notes
- Decided 2026-12-08: phase order P0 to P10 stands; no external deadline reorders it.
- Decided 2026-12-08: one person builds the whole solution in Claude Code; no team roles.
- Decided 2026-12-08: cloud-only models (ADR 0001, revises D5).
- Unrun so far: Docker Compose stack (no Docker daemon seen in the web VM), GitHub CI.
- Web VM: the Temporal test server needs `temporal.download` on the environment's network allowlist. A fresh VM
  also has no Python packages installed and defaults to Python 3.13 (project targets 3.12); see `docs/WEB_GUIDE.md`.

## Session log
| Date | Task | Result |
|---|---|---|
| 2026-12-09 | Web workflow adaptation (docs) | Committed `44a01b4` on a `claude/` branch: `make test-fast` 130 passed, 3 skipped; `ruff check .` clean. Not yet on `main`. |
| 2026-12-09 | P0.3 | Passed: 3 workflow tests ran. First try skipped (proxy 403 on `temporal.download`); host then allowed. |
