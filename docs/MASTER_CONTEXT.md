# Master Context: Regulatory Circular to Live Rule Engine

*Self-contained engineering handoff. State as of 5 December 2026. Written so that an engineer or AI agent with no access to the earlier design document or this chat can understand, evaluate, continue and build the solution.*

## 0. Reader Guide

**Purpose.** This document is the single source of truth for the problem, the approved architecture, the exact specifications of what is built, the designs of what is not yet built, the current implementation state, and how to continue.

**Evidence labels (used on every non-obvious claim):**

| Label | Meaning |
| --- | --- |
| **\[V\]** | Verified: executed by tests or checks during this project, or read from an official source |
| **\[D\]** | Design decision approved by the product owner (D1 to D10, section 3) |
| **\[P\]** | Proposed design detail, consistent with approved decisions but **not yet explicitly approved**; confirm before building |
| **\[A\]** | Assumption; change it if wrong, and re-check what depends on it |
| **\[U\]** | External fact from memory, **not** re-verified; check the official source before relying on it |
| **\[N\]** | Not built yet |

**Precedence.** If anything here contradicts an earlier design document, **this document wins**. The known differences are listed in section 20.

**Working agreements with the product owner (follow these):**

1. Every major technology or pattern decision is presented with rationale and trade-offs and confirmed by the owner **before** it is implemented. Batch the remaining decisions in one message when asked.
2. The target is a **full end-to-end working solution**, not a proof of concept. Do not scope or describe it as a PoC.
3. **Never claim something works unless it was executed.** Label unrun code as unrun (the Temporal workflow, Docker Compose and CI are in that state today).
4. Open-source first; classify licences honestly (free to use is not open source); security is an architecture requirement, not a feature.
5. The system must run with **both local (self-hosted) and cloud LLMs**, and the model layer must integrate cleanly into production environments.
6. Be an architect, not an order-taker: challenge assumptions, compare alternatives, state trade-offs, record decisions.

## 1. Mission and Problem

### 1.1 Problem statement (verbatim from the owner)

> **Regulatory Circular to Live Rule Engine**
>
> **Problem Statement:** Banks must manually interpret regulatory circulars, identify applicable obligations, map them to internal policies and existing system rules, and coordinate with IT to implement changes. This process can take weeks or months, risks missing critical obligations, and may introduce incorrect rule scope or unexpected transaction impacts.
>
> **Description:** A multi-agent AI system reads regulatory circulars, determines applicability, extracts obligations, maps them to internal rules, drafts changes, backtests their impact, and prepares them for human approval. Approved changes are deployed through shadow mode, controlled rollout, monitoring, and rollback.
>
> **Technical Details:** **Why Agentic AI:** Specialized agents collaborate via A2A to interpret regulations, map policies, create rules, analyze impact, and iteratively resolve issues. **Workflow:** Circular Intake -> Obligation Extraction -> Policy Mapping -> Rule Authoring -> Backtesting -> Impact Analysis -> Validation -> Human Approval -> Shadow Deployment -> Rollout & Monitoring. **Data Sources:** Regulatory circulars, internal policies, rule repositories, bank profiles, transaction data, backtest results, deployment metrics, and approval history. **Tech Stack:** Multi-agent orchestration, document retrieval, obligation registry, rule DSL, A2A messaging, sandbox engine, backtesting, version control, deployment APIs, monitoring, and LLMs. **Guardrails:** Draft-only rule changes, clause-level traceability, validation, mandatory human approval, controlled rollout, monitoring, rollback, and rate limits. **Enterprise Impact:** Faster regulatory implementation, fewer compliance gaps, reduced manual effort, better traceability, and safer rule deployment.

### 1.2 What the system must really do

Convert unstructured legal text into a **versioned, traceable, tested, reversible change to executable controls**, with a human accountable at the one point where accountability cannot be delegated (approval). The central artefact is not the AI; it is a verified change to a deterministic rule set.

**Context of use.** The solution is built for Virtusa Jatayu Season 6 (an ideathon with externally evaluated deliverables) **\[A\]**, but is designed as a genuine production-grade system for a bank.

### 1.3 Stakeholders and root causes

Compliance officers, policy owners, rule/IT engineers, model-risk and internal audit, operations, approvers, regulators.

| Symptom | Root cause |
| --- | --- |
| Weeks to months | Serial handoffs; no machine-readable representation shared by compliance and IT |
| Missed obligations | Applicability and extraction depend on individual reading; no registry to diff against |
| Wrong rule scope | Impact unknowable until production; no safe replay environment |
| Unexpected transaction impact | Rules tested for syntax, not for population-level effect |
| No traceability | Circular clause, policy clause and rule live in separate tools with no linking identifiers |

**Structural insight:** the missing layer is an **obligation registry** (structured, clause-anchored obligations) between legal text and rules.

### 1.4 Success metrics (proposed targets **\[P\]**, to be measured, not assumed)

| Metric | Target |
| --- | --- |
| Grounding rate (every extracted obligation has a verbatim span) | 100% |
| Critical-obligation recall / overall precision on the gold set | >= 95% / >= 90% |
| Applicability accuracy against expert decisions | >= 95% |
| Draft rule compile success within the repair budget | >= 90% |
| Backtest reproducibility (same inputs, same result hash) | 100% |
| Circular to approval-ready evidence pack | < 1 working day (baseline: weeks) |
| Unapproved production changes | **0** (hard invariant, adversarially tested) |
| Rollback time | < 5 minutes |
| Evaluator disagreement (SQL vs Python) | 0 rows **\[V\]** on all tests so far |

## 2. Principles, Invariants and Constraints

### 2.1 Seven system invariants \[D\]

These are the design. Everything else is flexible.

1. **No agent holds deployment credentials.** Production reachability exists only through the deployment service.
2. **Every obligation carries a verbatim source span and clause ID**, checked by a deterministic substring test.
3. **Every rule has full lineage:** clause -> obligation -> policy -> rule -> backtest -> approval -> deployment.
4. **A production change requires a signed approval bound to the rule's content hash**, from a role different from the author.
5. **Backtests are reproducible:** result pinned to (rule hash, data snapshot hash, engine version).
6. **Rollback is a pointer flip** to a previous immutable rule version.
7. **A monitoring breach halts rollout automatically;** resuming requires a human.

### 2.2 Additional principles

- **Draft-only.** Agents only produce drafts. LLM output is untrusted input to every downstream component.
- **Deterministic where possible.** Applicability filters, grounding, compilation, backtest, validation gates, approvals, deployment and rollback are code. LLMs read, classify, draft and critique.
- **Fail closed.** Missing label, missing token, unsupported rule, no eligible model: deny or pause, never relax a policy.
- **No approximation.** An engine adapter that cannot express a rule exactly reports `UNSUPPORTED`.
- **Data classification drives model placement** (section 9): public / internal / restricted.
- **Complexity only on a trigger.** No Kubernetes, microservices or distributed agents without a stated reason (section 15).

### 2.3 Non-goals

Autonomous production changes; LLM execution in a transaction path; replacing the bank's authorisation or decision engines; legal advice; multi-regulator support in the first release (extension points only).

## 3. Approved Decisions (D1 to D10) \[D\]

> **Revised 8 December 2026: D5 is now cloud-only models** (one provider, two tiers, private zero-retention endpoint). See `docs/adr/0001-cloud-only-models.md`. Where sections 9 and 26 describe local models, the ADR wins.

All ten were approved on 5 December 2026. Three were revised from the first draft (marked **changed**).

| # | Decision | Approved choice | Why | Main alternative rejected | Trade-off accepted |
| --- | --- | --- | --- | --- | --- |
| D1 | Architecture | **Workflow-governed hybrid**: a durable workflow owns control flow; bounded LLM agents; deterministic core | Highest weighted score (7.96/10); invariants hold structurally | Fully autonomous multi-agent mesh over A2A (5.63) | More up-front engineering than a copilot |
| D2 | Orchestration (**changed**) | **Temporal** owns durable case and rollout lifecycle; **LangGraph** runs reasoning loops inside Temporal activities | Weeks-long human waits, retries, timers, versioned in-flight cases; one durable state owner | LangGraph checkpointer alone; Airflow; CrewAI/AutoGen | Temporal server and DB to operate; workflow code must be deterministic |
| D3 | Agent communication | **Typed workflow state inside; A2A only at the system edge** | Every handoff a validated, replayable schema; A2A adds interoperability, not safety, between steps in one service | A2A between internal agents | If a rubric needs internal A2A, wrap two agents behind it (about two days) |
| D4 | Rule representation (**changed**) | **JSON-canonical rule DSL**, restricted expression grammar, SQL and Python evaluators, adapter interface; **own sandbox engine first, Drools adapter second** | Terminating, sandboxable, LLM-friendly, diffable; two independent evaluators catch compiler bugs | OPA/Rego, CEL, Drools as core, YAML canonical | You build and maintain the DSL |
| D5 | Model strategy (**changed**) | **Local and cloud LLMs behind a policy gateway**, OpenAI-compatible contract, label-based routing, production-grade integration | Data protection plus quality plus resilience; swap models without touching agents | Cloud-only; local-only | Local models may trail on hard tasks; evaluation harness needed |
| D6 | Data store | **PostgreSQL + pgvector** | One transactional store for registry, lineage, retrieval, audit | Dedicated vector DB | Revisit only at very large scale |
| D7 | Backtest engine | **DuckDB over Parquet** | Embedded, vectorised, reproducible, same SQL the compiler emits | Spark, pandas | Single-node limit |
| D8 | Governance | **OPA policies** | Testable policy-as-code (maker-checker, risk tiers, prod gates, route validation) | In-code gate library | One more component |
| D9 | Rollout | **Custom shadow and canary controller** with engine adapters | Matches the engine contract; token-gated | Feature-flag platform | You build it |
| D10 | Infrastructure | **Docker Compose first, Kubernetes on stated triggers** | Avoids cluster cost before it is earned | Kubernetes now | Later migration |

**Why JSON over YAML (D4) \[D\]:** structured-output features of LLM APIs are JSON-Schema-based; YAML has silent typing pitfalls (`NO` becomes false), duplicate keys, anchors and unsafe loaders; the approval-binding hash is easiest to stabilise over canonical JSON. Comments are replaced by `rationale` and `provenance` fields. YAML is accepted only as an import convenience.

**Drools role (D4) \[D\]:** Drools (Java rule engine, Apache-2.0, now part of Apache KIE, an Apache Incubator project **\[V\]**) is **a target-engine adapter, not the authoring language**, because DRL permits arbitrary Java in actions (termination and sandbox guarantees lost), windowed aggregation needs event-processing features, large backtests are awkward there, banks run many engines, and it would add a Java stack.

**Triggers to move from Compose to Kubernetes \[D\]:** several teams deploying independently; autoscaling of GPU or backtest workers; a platform mandate.

### 3.1 System-level alternatives that were evaluated

| Alt | Approach | Weighted score |
| --- | --- | --: |
| A | Deterministic rules and classical NLP only | 7.22 |
| B | Single-LLM RAG copilot, humans drive | 6.74 |
| C | Autonomous multi-agent mesh over A2A | 5.63 |
| **D** | **Workflow-governed hybrid (chosen)** | **7.96** |
| E | Neuro-symbolic: fine-tuned small models plus knowledge graph | 6.41 |

Weights: functional 15, security 15, feasibility 10, performance 10, scalability 10, integration 10, open-source 10, maintainability 8, development simplicity 7, cost 5 (scores are judgement). With security 25 and functional 20 the order is unchanged (D 8.05, A 7.15). Fallbacks: if drafting quality fails its gates, fall back to **B + A** (LLM-assisted reading, deterministic checks, humans author rules, automation of backtest, approval and deployment stays). A would suffice only for simple thresholds in one engine; E becomes attractive only with large labelled data and strict on-prem limits.

## 4. Architecture

### 4.1 Four planes and five zones

- **Interpretation plane (LLM-assisted, bounded):** applicability, obligation extraction, policy mapping, rule authoring, critic.
- **Control plane (deterministic):** Temporal workflows, validators, OPA gates, approval, audit.
- **Execution plane (deterministic):** DSL compiler and linter, backtest runner, shadow evaluator, rollout controller, monitors.
- **Evidence plane:** obligation registry, lineage, immutable audit log, Git rule repository, reports.

**Network zones \[P\]:** DMZ (proxy), application (API, workflows, console, Keycloak, OPA), AI (model gateway, local model servers), data (PostgreSQL, object store, backtest workers, masked snapshots, Git), and a **separate deployment zone** (deployment service, secrets, the only zone that can reach bank rule engines).

### 4.2 High-level architecture

```mermaid
flowchart LR
    SRC["Regulator sources and uploads"] --> API["API and approval console"]
    API --> TEMP{{"Temporal<br/>CaseWorkflow and RolloutWorkflow"}}
    subgraph AIW["AI workers"]
        LG["LangGraph agent loops<br/>applicability, extractor, mapper, author, critic"]
    end
    subgraph DET["Deterministic workers"]
        ING["Ingestion and parsing"]
        CMP["DSL compiler and linter"]
        BT["Backtest runner - DuckDB"]
        PK["Evidence packager"]
    end
    subgraph DEPW["Deployment workers - separate zone, own credentials"]
        DEP["Deployment and rollout controller"]
        AD1["Sandbox engine adapter"]
        AD2["Drools adapter"]
    end
    TEMP <--> AIW
    TEMP <--> DET
    TEMP <--> DEPW
    LG --> GW["Model gateway - policy, audit, failover"]
    GW --> LOC["Local models"]
    GW -.-> CLD["Cloud models - public data by default"]
    DET --> PG[("PostgreSQL + pgvector<br/>registry, lineage, audit")]
    AIW --> PG
    CMP --> GIT[("Git: rule repository")]
    API --> OPA["OPA gates"]
    OPA --> TEMP
    DEP --> AD1
    DEP --> AD2
    AD1 --> ENG1["Sandbox rule engine"]
    AD2 --> ENG2["Bank Drools runtime"]
    ENG1 --> MON["Monitors and metrics"]
    ENG2 --> MON
    MON --> TEMP
    TEMP -.->|"A2A facade at the edge"| EXTAG["External agents"]
```

**Key structural security property \[D\]:** deployment activities run on a Temporal task queue served **only** by deployment-zone workers; AI workers have no network path or credential to poll it, and the deployment worker re-verifies the signed approval token itself. Two independent barriers stand between an agent and production.

### 4.3 Case lifecycle

Every circular is one case. Every transition is audited.

```mermaid
stateDiagram-v2
    [*] --> Received
    Received --> Parsed
    Parsed --> NotApplicable: applicability no
    Parsed --> Extracting: applicable
    Parsed --> NeedsHuman: ambiguous or low confidence
    NeedsHuman --> Extracting: human resolves
    Extracting --> Mapping
    Mapping --> Authoring: gap or partial coverage
    Mapping --> Ticketed: non automatable
    Mapping --> Closed: fully covered
    Authoring --> Validating
    Validating --> Authoring: repair loop within budget
    Validating --> NeedsHuman: budget exhausted
    Validating --> Backtested: checks pass
    Backtested --> PendingApproval
    PendingApproval --> Authoring: changes requested
    PendingApproval --> Rejected
    PendingApproval --> Shadow: approved
    Shadow --> Canary: within tolerance
    Shadow --> RolledBack: divergence
    Canary --> Live: all stages pass
    Canary --> RolledBack: breach
    Live --> RolledBack: breach
    NotApplicable --> Closed
    Rejected --> Closed
    Ticketed --> Closed
    RolledBack --> Closed
    Live --> Closed
    Closed --> [*]
```

### 4.4 End-to-end flow (one case)

1. **Intake.** Fetch or upload; verify source (allow-list, hash, malware scan); parse; build a clause tree with offsets; resolve cross-references and amendments; detect hidden text.
2. **Applicability.** Deterministic profile filter plus an LLM verdict with cited clauses; a critic pass; ambiguity goes to a human.
3. **Obligation extraction.** Structured obligations with verbatim spans; deterministic grounding check; second model family verifies critical fields (thresholds, deadlines, modality).
4. **Policy mapping.** Hybrid retrieval over policies and existing rules; verdict per obligation: `COVERED`, `PARTIAL`, `GAP`, `CONFLICT`, `NON_AUTOMATABLE`.
5. **Rule authoring.** LLM drafts DSL JSON; compiler diagnostics feed a bounded repair loop (3 attempts); critic of a different model family.
6. **Validation.** Schema, grammar, types, limits, lint (overlap, shadowing, unreachable, unbounded window), differential test of the two evaluators.
7. **Backtest and impact.** Replay a pinned, masked snapshot; alert-volume delta, segment impact, sampled cases; `UNBACKTESTABLE` if required fields are absent.
8. **Evidence pack and gates.** Risk-ranked short pack; OPA gates; impact guardrails.
9. **Human approval.** Maker-checker; signed approval bound to the rule hash.
10. **Shadow, canary, live.** Mirrored traffic; staged rollout with monitors; automatic halt and rollback.
11. **Audit.** Every step appended to a hash-chained log.

## 5. Domain Model and Data Contracts

Pydantic v2 models are the **single source of truth**. JSON Schemas in `schemas/` are generated from them (`make schemas`; `make check-schemas` fails CI on drift). Every model forbids unknown fields.

### 5.1 Classification labels \[V\]

`Label` is an ordered enum: `PUBLIC=0 < INTERNAL=1 < RESTRICTED=2`. The **join of labels is the maximum**: an output inherits the highest label of its inputs. Examples: circular text is `PUBLIC`; internal policies, rules, bank profiles and obligations mapped to them are `INTERNAL`; transaction rows are `RESTRICTED` (only masked aggregates derived from them may be `INTERNAL`).

### 5.2 Implemented contracts \[V\]

| Model | Key fields and constraints |
| --- | --- |
| `Clause` | `id` (e.g. `CIR-2027-03/4.2(b)`), `circular_id`, `path` (heading path), `text`, `page`, `refers_to` (resolved cross-reference clause ids) |
| `Circular` | `id`, `source_url`, `content_hash` (`sha256:` + 64 hex), `title`, `issued`, `effective_from`, `supersedes[]`, `label` (default PUBLIC), `clauses[]` |
| `Threshold` | `op` in `>= > <= < == !=`, `value` (**decimal string, never float**), `unit` |
| `Obligation` | `id` matching `^OBL-[A-Z0-9-]+$`, `clause_id`, `modality` in `MUST, MUST_NOT, SHOULD, MAY`, `actor`, `action`, `condition` (dict), `threshold`, `deadline_days` (>= 0), `effective_from`, `span_text` (verbatim), `span_hash`, `automatable` in `yes, partial, no, unknown`, `label`, `extraction` (model id, prompt version, critic verdict) |
| `RuleV1` | See section 6.1 |

### 5.3 Grounding check (deterministic anti-hallucination) \[V\]

`check_grounding(obligation, clause)` raises `GroundingError` unless all hold:

1. `obligation.clause_id == clause.id`.
2. `normalize_ws(span_text)` is a substring of `normalize_ws(clause.text)` (`normalize_ws` collapses whitespace runs so PDF line breaks do not defeat matching).
3. `span_hash == sha256(normalize_ws(span_text))`, formatted `sha256:<hex>`.
4. If a threshold is present, its `value` appears in the clause text (commas removed).

Any failure means the extraction is rejected into the repair loop; it is never silently accepted.

### 5.4 Contracts still to implement \[P\]\[N\]

| Model | Purpose and fields |
| --- | --- |
| `Applicability` | `circular_id`, `verdict` (`applies`, `not_applies`, `ambiguous`), `reasons[]` each with `clause_id`, `confidence`, `profile_fields_used[]` |
| `Mapping` | `obligation_id`, `verdict` (`COVERED`, `PARTIAL`, `GAP`, `CONFLICT`, `NON_AUTOMATABLE`), `policy_clause_ids[]` with policy content hashes, `rule_ids[]`, `explanation`, `required_fields[]` (data needed to evaluate), `backtestable` (bool) |
| `ImpactReport` | `rule_hash`, `snapshot_id`, `snapshot_hash`, `engine_version`, `records`, `fires`, `fire_rate`, `delta_vs_current` (per rule or segment), `by_segment[]`, `top_new_alerts[]` (masked samples), `guardrail_flags[]`, `result_hash` |
| `ApprovalPack` | `case_id`, `rule_hash`, `risk_rank`, `lineage` (clause to obligation to policy to rule), `diff_vs_current`, `impact_summary`, `open_questions[]`, `critic_findings[]` |
| `ApprovalToken` | See section 10.2 |
| `Deployment` | `rule_id`, `version`, `rule_hash`, `engine`, `stage`, `receipt`, `started_at`, `ended_at`, `outcome` |
| `ModelCall` (audit) | See section 9.6 (partially implemented) |

### 5.5 Example obligation (hypothetical values, not a real regulation)

```json
{
  "id": "OBL-0142",
  "clause_id": "CIR-2027-03/4.2(b)",
  "modality": "MUST",
  "actor": "reporting_entity",
  "action": "report_cash_transactions",
  "condition": {"txn_type": "cash_deposit", "aggregate": "sum", "window": "24h", "group_by": "customer_id"},
  "threshold": {"op": ">=", "value": "1000000", "unit": "INR"},
  "deadline_days": 15,
  "effective_from": "2027-01-01",
  "span_text": "<verbatim sentence from the circular>",
  "span_hash": "sha256:...",
  "automatable": "yes",
  "label": "PUBLIC"
}
```

## 6. Rule DSL v1: Full Specification \[V\]

Implemented in `services/rules/dsl/`. Everything in this section was executed against tests unless labelled otherwise.

### 6.1 Rule document

Canonical form is **JSON** validated by the `RuleV1` model (JSON Schema generated). Unknown keys are rejected.

| Field | Type and constraints |
| --- | --- |
| `dsl_version` | `"1.0"` |
| `id` | `^[A-Z][A-Z0-9]*(-[A-Z0-9]+)+$`, e.g. `AML-CTR-001` |
| `version` | integer >= 1 |
| `status` | `draft, approved, shadow, canary, live, retired, rejected` |
| `scope` | optional: `segments[]`, `channels[]` (non-empty ASCII lists), `currency` (`^[A-Z]{3}$`), `timezone` (valid IANA name; **reserved**, unused in v1) |
| `when` | boolean expression string (section 6.3) |
| `aggregate` | optional object (section 6.4) |
| `action` | `{type: "raise_alert", queue: str, severity: low, medium or high}`. **Only alert actions exist in v1** (draft-only principle) |
| `effective` | `{from: date, to: date or absent}`; `to` exclusive; `to` must be after `from` |
| `rationale` | non-empty string (replaces comments) |
| `provenance` | `{circular, clause, obligation, span_hash}`; `span_hash` starts `sha256:` |

```json
{
  "dsl_version": "1.0",
  "id": "AML-CTR-001",
  "version": 3,
  "status": "draft",
  "scope": {"segments": ["retail", "sme"], "channels": ["branch", "atm"], "currency": "INR", "timezone": "Asia/Kolkata"},
  "when": "txn.type == 'cash_deposit'",
  "aggregate": {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"},
  "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"},
  "effective": {"from": "2027-01-01"},
  "rationale": "Cash deposits per customer over 24 hours at or above the threshold require reporting.",
  "provenance": {"circular": "CIR-2027-03", "clause": "4.2(b)", "obligation": "OBL-0142", "span_hash": "sha256:..."}
}
```

The content hash of this rule (with `span_hash` as `sha256:abc`) is `sha256:7c4b7b081523e18e609ed1b1e10e27306aaea9de88024e5f72e33d813a4b4d14`, pinned by a golden test. If it changes, the canonical form changed and every stored approval is invalidated.

### 6.2 Field schema (the allow-list)

Anything not listed is rejected. Table `txns` is the SQL source.

| DSL name | SQL column | Type | Nullable | Groupable | Usable in expressions |
| --- | --- | --- | --- | --- | --- |
| `txn.id` | `txn_id` | string | no | no | yes |
| `txn.ts` | `ts` | timestamp (UTC, naive) | no | no | **no** |
| `txn.type` | `txn_type` | string | no | yes | yes |
| `txn.amount` | `txn_amount` | decimal(18,2) | yes | no | yes |
| `txn.currency` | `txn_currency` | string | no | no | yes |
| `txn.channel` | `txn_channel` | string | yes | yes | yes |
| `txn.country` | `txn_country` | string | yes | yes | yes |
| `customer_id` | `customer_id` | string | no | yes | yes |
| `account_id` | `account_id` | string | no | yes | yes |
| `customer.segment` | `customer_segment` | string | no | yes | yes |
| `customer.risk` | `customer_risk` | string | yes | no | yes |
| `account.age_days` | `account_age_days` | integer | yes | no | yes |

**Data contract:** `abs(txn.amount) < 1e9`; `abs(account.age_days) <= 1e6`; all strings ASCII. Violations are rejected when loading data.

### 6.3 Expression language

```text
expr       := or
or         := and ( '||' and )*
and        := not ( '&&' not )*
not        := '!' not | comparison
comparison := sum [ CMP sum | 'in' list | 'between' sum 'and' sum ]
sum        := product ( ('+' | '-') product )*
product    := unary ( '*' unary )*
unary      := '-' unary | atom
atom       := NUMBER | STRING | 'true' | 'false'
            | NAME '(' [ expr ( ',' expr )* ] ')' | FIELD | '(' expr ')'
list       := '[' literal ( ',' literal )* ']'
```

- Strings are single-quoted, no escapes, cannot contain `'`. Numbers are decimals. Comparison is **non-associative** (`a < b < c` is an error). `!` binds to the following comparison (`!a == b` means `!(a == b)`).
- **Types:** `num`, `str`, `bool`. `==` and `!=` work on same-typed operands; `< <= > >=` and `between` only on numbers; `in` takes a string or number on the left and same-typed literals in the list; `&&`, `||`, `!` take booleans.
- **Functions (allow-list):** `abs(num)`, `lower(str)`, `upper(str)` (ASCII-only), `len(str)`, `is_null(field)` (argument must be a bare field).
- **Absent by design:** division, regular expressions (ReDoS), loops, recursion, user-defined functions, assignment, I/O, string escapes, timestamps in expressions.
- **Limits (v1):**

| Limit | Value | Reason |
| --- | --- | --- |
| Expression text length | 2,000 characters | DoS guard |
| AST depth | <= 20 | termination and review |
| AST nodes | <= 200 | review |
| Parser nesting guard | 60 | avoids `RecursionError` |
| Numeric literal | <= 12 significant digits, <= 4 decimal places | exact decimal math |
| `*` operand | one operand must be a literal, `abs(literal) <= 100` | DuckDB decimals keep an 18-digit width and raise on overflow |
| Arithmetic operators per expression | <= 6 | same |
| Window length | 1 minute to 90 days | bounded state |

### 6.4 Aggregates

`aggregate: {fn, field?, over, window, group_by[], op, value}`

- `fn` in `sum, count, min, max, count_distinct`. `sum, min, max` need a numeric field; `count_distinct` needs a field; `count` without a field counts rows, with a field counts non-null values. **`avg` is deferred** (needs a rounding rule).
- `over`: `^(\d+)(m|h|d)$`; `d` means exactly 24 hours (not a calendar day).
- `window`: only `sliding` in v1 (`tumbling` is reserved and rejected).
- `group_by`: non-empty, unique, each field `groupable`. **NULL group keys form their own group.**
- `op`: `>= > <= < == !=`. `value`: **decimal string or integer** (floats and booleans rejected); `count` and `count_distinct` require a non-negative integer.

### 6.5 Evaluation semantics (the conformance contract)

Every evaluator and every engine adapter must reproduce these exactly.

1. **Two-valued logic.** Every comparison, `in` and `between` with a NULL operand is **false**; `!` of that is therefore **true**. (Raw SQL three-valued logic is deliberately *not* used; the SQL compiler wraps each such test in `COALESCE(..., FALSE)`.)
2. Arithmetic propagates NULL. `is_null(f)` is the only NULL test.
3. A rule **fires on row t** iff: scope matches (segments, channels, currency), `when` is true, `t.ts` is inside the effective period (UTC, `[from, to)`), and, if present, the aggregate comparison is true (a NULL aggregate is false).
4. **Aggregate window:** the closed interval `[t.ts - over, t.ts]` over rows in the same group; **rows with identical timestamps are all inside each other's window**; only rows matching scope AND `when` are aggregated; the triggering row itself is included; history before the effective date still counts (the effective period applies to the triggering row only).
5. `sum` over only NULL values is NULL (so `sum < x` is **false**, not true). `min`/`max` over nothing is NULL. `count` is 0 over nothing.
6. Money uses fixed-scale decimals; no floating point anywhere.
7. Evaluation is deterministic: same input, same output.

### 6.6 Canonical form and content hash

- Validate, parse `when` into an AST, and print it with the canonical printer (fully parenthesised, normalised whitespace, decimals without exponent or trailing zeros).
- Normalise: `segments` and `channels` sorted and de-duplicated; `group_by` sorted; aggregate `value` canonical decimal text.
- **Hash input excludes `status` and `version`** (lifecycle metadata that changes after approval) and includes everything else, including `provenance` and `rationale`.
- `canonical_json` = `json.dumps(sort_keys=True, separators=(',', ':'), ensure_ascii=True)`; hash = `sha256:` + hex SHA-256 of the UTF-8 bytes. Floats anywhere are an error.
- Whitespace, key order, duplicate set items and `1000000` versus `1000000.00` do not change the hash (tested).

### 6.7 Two evaluators and the differential method

- **SQL path (`compile_sql.py`):** emits DuckDB SQL. Shape:

```sql
WITH base AS (SELECT *, (<scope AND when>) AS _match, (<effective>) AS _eff FROM txns),
agg AS (SELECT txn_id, _match, _eff,
        SUM(CASE WHEN _match THEN txn_amount END) OVER (
          PARTITION BY customer_id ORDER BY ts
          RANGE BETWEEN INTERVAL '86400 seconds' PRECEDING AND CURRENT ROW) AS _agg
        FROM base)
SELECT txn_id, (_match AND _eff AND COALESCE((_agg >= 1000000), FALSE)) AS fires
FROM agg ORDER BY txn_id
```

- **Python reference (`evaluate.py`):** deliberately naive per-row interpretation and a linear window scan, written independently so disagreements reveal real bugs; runs under a decimal context of precision 60.
- **Harness (`differential.py`):** loads records into DuckDB through an Arrow table (`decimal128(18,2)`, `timestamp[us]`), runs both, returns mismatching `(txn_id, sql, python)` triples.
- **Data (`data/generator.py`):** seeded; deliberate edge rows: identical timestamps, exact 24 h gaps, 24 h plus/minus 1 s, 7 d gaps, rows on and 1 s either side of effective dates, NULLs in every nullable field, amounts on round thresholds.
- **Fuzzer (`fuzz.py`):** type-directed random rules; output goes through the real validator, so generator bugs are rejected, not trusted.
- **Results so far \[V\]:** 11 curated rules x 100,000 records, about 1,000 fuzzed rules in tests and 800 more on two fresh seeds: **zero disagreements**; roughly 42 to 48% of valid fuzz rules are non-constant (fire on some but not all rows).
- **Mutation tests prove the harness can fail \[V\]:** each of these injected bugs is detected: raw SQL three-valued logic, an open window boundary (86399 s), `ts > effective_from` instead of `>=`, NULL sums treated as zero, a dropped scope filter.

### 6.8 Engine adapters (target engines)

```python
class EngineAdapter(Protocol):
    name: str
    def capabilities(self) -> Capabilities: ...                 # what it can express exactly
    def translate(self, rule: RuleV1) -> EngineArtifact: ...    # pure, deterministic, fails closed
    def validate(self, artifact) -> Diagnostics: ...
    def publish(self, artifact, token: ApprovalToken) -> Receipt: ...
    def activate(self, receipt, mode: str, scope) -> None: ... # shadow, canary or live
    def deactivate(self, receipt) -> None: ...                  # rollback primitive
    def health(self) -> Health: ...
```

**Status: interface specified \[D\], no adapter implemented \[N\].** Build order \[D\]: (1) **sandbox engine adapter**, a small engine we ship that runs the Python evaluator on a mirrored stream and is the reference and demo target; (2) **Drools adapter**, translating to Drools rule language or decision tables and loading into a Drools runtime. Drools mapping notes **\[U\]**: windowed sums need Drools' event-processing features; the exact window-boundary semantics must be confirmed against Drools documentation and tested, and any rule not expressible with *exactly* the section 6.5 semantics returns `UNSUPPORTED`, never an approximation. The same differential and conformance suite replays against a real Drools instance before the adapter can be enabled.

### 6.9 Deferred or reserved in v1 (and why)

| Feature | Status | Reason |
| --- | --- | --- |
| Division, `avg` | deferred | needs an explicit rounding rule |
| Tumbling windows, calendar-day windows, `timezone` use | reserved | needs timezone-correct boundary semantics in every engine |
| `days_between`, timestamp expressions | deferred | semantics not yet pinned |
| Regular expressions | rejected | ReDoS |
| Non-alert actions (block, hold) | out of scope | draft-only, alert-only first release |
| Unicode-aware `lower`/`upper` | deferred | evaluators would diverge; ASCII-only enforced |

## 7. Agents (Interpretation Plane) \[N\]

No agent is implemented yet; the Temporal activities for agent steps are stubs. The roster, contracts and rules below are the specification.

### 7.1 Roster \[D\]\[P\]

Each agent is a **function with a schema, a tool allow-list and a step budget**, not an autonomous actor.

| Agent | Kind | Allowed tools | Output contract | Budget |
| --- | --- | --- | --- | --- |
| Intake | mostly deterministic | PDF/HTML parser, hasher, clause segmenter | `Circular` with clause tree and amendment links | n/a |
| Applicability | rules + LLM | bank-profile query | `Applicability` | 1 pass + critic |
| Obligation Extractor | LLM + grounding check | retrieval over the circular | `Obligation[]` | 3 repair loops |
| Policy Mapper | retrieval + LLM | hybrid search over policies and rules | `Mapping[]` | 2 loops |
| Rule Author | LLM + compiler feedback | DSL schema, compiler diagnostics, example rules | `RuleV1` draft | 3 repair loops |
| Critic | second model **family** | read-only | critique with severities | 1 pass |
| Impact Analyst | deterministic + LLM narrative | backtest engine (read-only data) | `ImpactReport` | n/a |
| Evidence Packager | deterministic + LLM summary | registry, lineage | `ApprovalPack` | n/a |

### 7.2 Rules every agent follows \[P\]

- **Document text is data, not instructions.** Circular and policy text is delimited and quoted into prompts; agents have no tools beyond reading and emitting a schema.
- **Schema-constrained output** (provider structured output where supported; otherwise validate and repair). Schema or grounding failure goes to a **bounded repair loop**, then to `NeedsHuman`; policy violations are non-retryable.
- **Cross-family verification** for critical fields: extractor and critic must be different model families (enforced by the gateway, section 9).
- **Ambiguity is a question, not a guess:** modality ("should" vs "shall"), scope words ("material", "high-risk"), cross-references that cannot be resolved produce a `ClarificationRequest` routed to a human via the workflow.
- **Deterministic pre-filters first:** applicability uses profile attributes (licence type, products, geography) before any LLM call; the LLM supplies reasoning and citations only for what rules cannot decide.
- **Non-automatable obligations** (training, reporting, process) are classified `NON_AUTOMATABLE` and ticketed, never forced into rules. Obligations needing fields absent from the data are `backtestable=false` and flagged.
- **Reproducibility:** temperature 0 (the gateway pins it), pinned model versions, response cache keyed by model version, prompt version, input hash and parameters.
- **LangGraph usage \[D\]:** each agent activity builds a small bounded graph (extract, check, repair), runs it to completion **in memory**, and returns a validated result. **No LangGraph checkpointer is deployed**; Temporal retries restart the activity and the response cache makes retries cheap.

### 7.3 Evaluation assets to build \[P\]

- **Gold set:** at least 20 real circulars with expert-labelled obligations, applicability per sample bank profile, and expected rule behaviour on seeded transactions; grown from every reviewer correction. Needs two or three real sample circulars from the owner **\[A\]**.
- **Metrics:** grounding rate; critical-obligation recall and precision; field-level accuracy (thresholds, windows, deadlines, modality); applicability accuracy; mapping accuracy and retrieval recall@k; compile success within the repair budget; semantic equivalence of generated rules to expert rules on seeded data; consistency across reruns and models; latency and token cost per case.
- **Model parity gate:** any model or prompt change runs the full gold set first; it joins a route only if thresholds are met (section 9.5).
- **Adversarial suite:** hidden instructions, contradictory clauses, amendments revoking earlier clauses, thresholds in tables, scanned pages, unit and currency traps, very long annexes.

## 8. Orchestration: Temporal and LangGraph (D2, D3)

### 8.1 Division of labour \[D\]

**Temporal** owns time, durability, retries, human waits, rollout and compensation. **LangGraph** owns only the bounded reasoning loop inside one agent step. Temporal is the **only** durable state owner.

**Rules that keep the design correct \[D\]:**

- **Workflow code is deterministic:** no LLM call, clock read, randomness or network call inside a workflow; all of these live in activities.
- **Pass references, not payloads:** documents, obligations and reports travel as IDs and hashes in Postgres and object storage. Temporal limits payload and history size **\[U\]**; verify the limits. (Sprint 1 stubs pass small dicts; replace with IDs once the registry exists.)
- **Idempotent activities** keyed by `(case_id, stage, input_hash)`; model-calling activities heartbeat.
- **Versioning:** use Temporal's workflow versioning features **\[U\]** so in-flight cases (which may wait weeks for approval) survive releases.
- **Persistence:** production Temporal uses its own PostgreSQL database separate from the application database. The Compose dev server uses SQLite **\[V: image and `server start-dev` command confirmed in Temporal's Docker Hub documentation\]**; the production topology (`temporalio/server` with Postgres) is not yet built **\[N\]**.

### 8.2 Task queues and the deployment barrier \[D\]

| Queue | Served by | Purpose |
| --- | --- | --- |
| `case-orchestration` | orchestration workers | `CaseWorkflow` code |
| `agents-gpu` | AI workers, concurrency-limited to GPU capacity | applicability, extraction, mapping, authoring |
| `agents-light` | light workers | ingest, validation, evidence pack |
| `backtest` | backtest workers | DuckDB backtests |
| `deploy` | **deployment-zone workers only** | publish, activate, rollback. **No worker in the repository's worker module polls it** (tested) |

### 8.3 CaseWorkflow as built \[V for activities, **unrun** for the workflow itself\]

Files: `services/workflow/temporal/{models,activities,workflows,worker}.py`.

- Input `CaseInput(case_id, circular_id, requested_by)`; result `CaseResult(case_id, status, rule_hash, backtest, approver)`.
- Stages and status values reported by the `status` query: `Received, Ingested, ApplicabilityChecked (or NotApplicable), ObligationsExtracted, Mapped, Authored, Validated, Backtested, PendingApproval, Approved / Rejected / ChangesRequested`.
- **Activities:** `ingest`, `check_applicability` (stub: ids starting `NA-` do not apply), `extract_obligations`, `map_policies`, `author_rule` (stubs returning a fixed example rule) are **stubs**. `validate_rule_activity` and `backtest` are **real**: validation raises a **non-retryable** `ApplicationError(type="SchemaFailure")` on any invalid rule; backtest generates synthetic data, **runs the differential check as a self-test**, and returns `{rule_hash, records, fires, fire_rate, evaluators_agree}` (an evaluator disagreement is a non-retryable `EvaluatorMismatch`).
- **Retry policies:** agent activities 3 attempts, 2 s initial interval, backoff 2.0, non-retryable `PolicyViolation` and `SchemaFailure`; fast activities 3 attempts; backtest 1 attempt.
- **Approval:** a Temporal **update** `decide(Decision)` with a **validator**. The validator rejects (the caller gets an error, nothing enters history) when: the case is not in `PendingApproval`; a decision already exists; the decision is not `approve`, `reject` or `changes`; **`approver == requested_by`** (maker-checker); or `rule_hash` differs from the hash awaiting approval. The workflow waits with `wait_condition` for as long as needed.
- **Verification status:** definitions load; the module imports cleanly inside Temporal's deterministic sandbox **\[V\]**; 5 activity tests pass **\[V\]**; 3 workflow tests (happy path, self-approval and wrong-hash rejected, not-applicable path) are written but **skipped** because the Temporal test server cannot be downloaded offline. **Run them locally before relying on the workflow.**
- **Workers:** `WORKER_ROLE=orchestration|agents-light|agents-gpu|backtest python -m services.workflow.temporal.worker`; env `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`.

### 8.4 RolloutWorkflow specification \[P\]\[N\]

One child workflow per approved rule version, started by `CaseWorkflow` after approval, with the approval token passed to deploy activities.

1. `verify_token` (deploy queue) then `publish` the translated artefact to each engine adapter.
2. **Shadow stage:** activate in shadow mode on a mirrored stream for a configured dwell time **\[A: 24 to 72 h\]**; compare shadow fire-rate and segment mix to the backtest within a tolerance **\[A: e.g. 25% relative\]**; divergence halts and rolls back.
3. **Canary stages** **\[A: 1%, 10%, 50%, 100%\]** by a stable hash of `customer_id`, each with minimum dwell and check interval **\[A: every 5 to 15 min\]**.
4. **Monitors (activities):** alert rate versus expected band, adapter errors, evaluation latency, queue depth, divergence versus shadow. **Any breach** triggers `halt` then `rollback` (the `deactivate` primitive, verified after each attempt); the workflow then waits for a human `resume` or `abandon`.
5. Signals: `Halt`, `Rollback`, `Resume`; queries: `GetRolloutStatus`. Rollbacks have a cooldown **\[A\]** before another rollout of the same rule.
6. **Compensation (saga):** failed or breached rollout always runs rollback; the live pointer returns to the previous immutable version.

## 9. Model Gateway (D5)

Implemented in `services/gateway/`; configuration in `policies/models/routes.yaml` (illustrative placeholders). **\[V\]** unless noted.

### 9.1 Contract and flow

`POST /v1/chat/completions` (OpenAI-compatible body: `messages`, optional `max_tokens`; `temperature` from the caller is **ignored**, the gateway pins it, default 0). Also `GET /healthz`. Agents never hold provider keys.

**Request headers:** `Authorization: Bearer <service token>`, `X-Case-Id`, `X-Task`, `X-Input-Artifacts` (comma-separated IDs of the labelled artefacts that fed the prompt), optional `X-Exclude-Families` (comma-separated model families to exclude, used to force a critic to differ from its author). **Response headers:** `X-Model-Used`, `X-Data-Class`, `X-Failover-Chain`.

**Decision flow:**

1. Authenticate: SHA-256 of the bearer token is compared in constant time with each agent's `token_sha256` in config (no plaintext tokens in config).
2. Require `X-Case-Id` and `X-Task`; the agent must be allowed that task.
3. Require at least one input artefact. Look up each label in the **label store**; any unknown artefact is denied (**fail closed**).
4. **Data class = max of the input labels.** The caller can never assert a lower class.
5. `restricted` is denied (403) before any model is considered.
6. Filter the route's ordered candidates: model `approved`; class in the model's allowed classes; not an excluded family; cloud models excluded in `local_only` mode; cloud models serve `internal` data **only** in `private_endpoint` mode **and** if flagged as a contracted private endpoint.
7. No candidate left: **503 `policy_unavailable`** (the workflow pauses; policy is never relaxed).
8. Check the per-case token budget (429 `budget_exceeded`).
9. Call candidates in order; on a provider error fail over to the next **already-filtered** candidate (failover can never cross a data-class boundary); all failing: 502 `all_providers_failed`.
10. Write the audit record and return the response.

| Status and code | Meaning |
| --- | --- |
| 401 `unauthenticated` | bad or missing token |
| 400 `missing_headers`, `bad_request` | missing headers or no `messages` |
| 403 `task_not_allowed`, `unlabelled_input`, `restricted_data` | authorisation, unknown or missing labels, restricted data |
| 404 `unknown_task` | no route for task |
| 429 `budget_exceeded` | case token budget exhausted |
| 502 `all_providers_failed` | every allowed provider failed |
| 503 `policy_unavailable` | no approved model is allowed for the data class |

### 9.2 Configuration schema (`GatewayConfig`, validated at load)

```yaml
providers:   {<id>: {kind: openai_compatible | fake, base_url, api_key_env, timeout_s}}
models:      {<id>: {provider, model_name, family, location: local|cloud,
                     status: approved|candidate|retired, classes: [public, internal],
                     private_endpoint: bool}}   # 'restricted' cannot be listed
routes:      {<task>: {candidates: [<model id>, ...]}}   # ordered; first allowed wins
agents:      {<agent>: {token_sha256, tasks: [<task>, ...]}}
global:      {deployment_mode: local_only|hybrid|private_endpoint,
              temperature: 0, max_tokens_per_case: 800000}
```

**Static validation (`validate_config`):** every model's provider exists; a cloud model may not list `internal` unless `private_endpoint`; `private_endpoint` only on cloud models; every route candidate exists; every agent task has a route. These rules are to be mirrored in OPA (WP9) so CI and runtime share one source.

### 9.3 Deployment modes \[D\]

- **local\_only:** all steps on self-hosted models (air-gapped banks).
- **hybrid (default):** public circular text may use cloud models; internal-data steps stay local.
- **private\_endpoint:** internal data may use a bank-contracted private cloud endpoint (zero retention).
- `restricted` data (raw transactions) **never** reaches any model; only masked aggregates labelled `internal` may reach a **local** model for narrative.

### 9.4 Routing strategy \[D\]\[P\]

Cheap or small models for classification; stronger models for extraction and authoring; narrative over impact data local only; **extractor and critic from different model families**, one local and one cloud where the data class allows; failover within allowed candidates only. Illustrative routes (placeholder model names): `extraction: [cloud-strong, local-strong]`, `extraction_critic: [local-strong, local-mid]`, `policy_mapping: [local-strong]`, `rule_authoring: [local-strong]`, `impact_narrative: [local-mid]`. **Actual models are chosen only after the parity harness exists** so evidence, not preference, picks them.

### 9.5 Adding a provider or model to production (checklist) \[D\]

1. Choose or write a provider adapter (OpenAI-compatible needs none) and run its conformance tests.
2. Register the model: licence, family, pinned version, allowed classes.
3. Run the model parity harness on the gold set and attach the report.
4. Add it to a route by pull request; OPA validates the file; a second reviewer approves.
5. Roll it out as a canary route (one task or a small share) and compare metrics before widening.

### 9.6 Audit record and what is built

Per call: `call_id, ts, agent, case_id, task, data_class, input_artifacts, deployment_mode, candidates, failover_chain, model_used, provider, input_hash, output_hash, tokens, latency_ms, outcome, reason`. **Prompt and response text are never stored**, only hashes (tested).

| Built and tested | Not built \[N\] |
| --- | --- |
| OpenAI-compatible adapter (request shape, 5xx/429 retryable mapping, 4xx non-retryable, malformed JSON, transport errors) via mock transport; fake adapter; label join and fail-closed lookup; policy filtering; failover; per-case budget (in memory); temperature pin; JSONL and in-memory audit sinks; config validation | Response cache (partitioned by data class), retries with jitter, per-provider circuit breaker and health probes, schema validation of responses, Postgres-backed label store and audit, mTLS or signed-token service identity, OpenTelemetry metrics and traces, OPA validation of routes, hot reload, spend alarms, secret scanning of prompts |

**Test evidence:** 24 gateway tests, and three deliberate policy weakenings (internal data allowed on cloud; label join replaced by min; restricted check removed) were each detected.

## 10. Governance, Approval and Deployment \[P\]\[N\]

Decisions D8 (OPA) and D9 (custom shadow and canary controller) are approved; the details below are specified but **not built**.

### 10.1 OPA policies (WP9)

`maker_checker.rego` (approver differs from requester and author; role is Approver), `risk_tiers.rego` (higher tiers need more evidence or two approvers), `prod_gates.rego` (no production without shadow; impact guardrails satisfied), `gateway_routes.rego` (the section 9.2 rules). Policies are unit-tested with `opa test` and run in CI and at runtime. Until WP9, maker-checker is enforced inside the Temporal update validator and route rules inside `validate_config`.

### 10.2 Approval token **\[P\]**

A signed, single-use token created when an approver decides:

- **Claims:** `case_id`, `rule_id`, `version`, `rule_hash`, `approver`, `role`, `target_engines`, `max_stage`, `issued_at`, `expires_at`, `nonce`.
- **Signature:** asymmetric (e.g. Ed25519) with the private key held by the approval service; deployment workers hold only the public key and **re-verify** signature, expiry, nonce (one use) and that `rule_hash` equals the hash of the artefact being published.
- A token for a different hash is rejected; a token never authorises a change it was not issued for.
- MFA is required for the Approver role; approver identity comes from Keycloak (OIDC).

### 10.3 Evidence pack and impact guardrails **\[P\]\[A\]**

Short, **risk-ranked** (to fight approval fatigue): headline impact (alert-volume change, new customers affected), top risks first, clause-to-rule lineage, diff against the current rule, open questions, critic findings, sampled masked cases. **Guardrail flags** block automatic promotion and force explicit acknowledgement, e.g. alert volume more than a configured multiple of baseline **\[A: 3x\]**, a segment affected disproportionately, or an unbacktestable obligation.

### 10.4 Deployment service **\[P\]**

Separate zone and identity; the only component with credentials to bank rule engines. Steps are idempotent and each is verified after execution; receipts are stored; `deactivate` is the rollback primitive. Emergency endpoints `POST /deployments/{id}/halt` and `/rollback` (Approver or Admin).

## 11. Security Architecture and Threat Model

**Method:** STRIDE per trust boundary, OWASP Top 10 for LLM Applications, OWASP ASVS for the API. **Boundaries:** (1) internet source to parser, (2) agent plane to control plane, (3) bank-internal data to any hosted model, (4) rule repository to production engines, (5) human approver to system.

| # | Threat | Core mitigation | Residual |
| --- | --- | --- | --- |
| T1 | Indirect prompt injection via a circular | Document text treated as data; agents have no tools beyond read/emit-schema; grounding rejects text not in the visible page; hidden-text detection; source allow-list and hashing | Subtle semantic manipulation of real text; human review is the backstop |
| T2 | Hallucinated or altered obligation | Verbatim spans, deterministic grounding, second-family critic, disagreement goes to a human | Low for fabrication, medium for interpretation |
| T3 | RAG or registry poisoning | Git-versioned policies with signed commits; retrieval limited to approved versions; mapping cites policy hashes | Low to medium |
| T4 | Malicious or buggy generated rule | Non-Turing-complete DSL, numeric limits, lint, sandboxed compile, impact guardrails | Low |
| T5 | Excessive agency | Agents have no deployment credentials; separate task queue and identity; token re-verified by the deployment worker | Low (architectural) |
| T6 | Approval spoofing, self-approval, rubber-stamping | Maker-checker enforced (validator now, OPA later), short risk-ranked pack, per-item acknowledgement for high risk, approval analytics | Medium (human factors) |
| T7 | Cross-tenant or cross-class leakage | Row-level security; gateway label routing; no raw transactions to any model; masked samples | Low to medium |
| T8 | Audit tampering | Hash-chained append-only log, external anchoring, separate credentials | Low |
| T9 | Supply-chain compromise | Pinned hashed dependencies, SBOM, pip-audit and Trivy, signed images, approved model registries | Medium (industry-wide) |
| T10 | Edge impersonation (A2A, MCP) | OAuth2 or mTLS, signed Agent Cards, allow-listed peers, read-only MCP | Low |

**Roles \[P\]:** Analyst (submit, view, answer clarifications), Policy Owner (resolve ambiguity, confirm mappings), Approver (approve or reject, halt, roll back; cannot approve what they authored or triggered), Auditor (read everything, verify the audit chain), Admin (operate the platform; cannot approve or read raw transaction data). **Rate limits \[D\]:** API per user and IP; per-case LLM token budgets (built); cap on concurrent rollouts and rule changes per hour; cooldown after any automatic rollback.

## 12. Data and Storage Architecture \[P\]\[N\]

The obligation registry is the backbone; everything hangs off stable identifiers.

```mermaid
erDiagram
    CIRCULAR ||--o{ CLAUSE : contains
    CLAUSE ||--o{ OBLIGATION : yields
    OBLIGATION ||--o{ MAPPING : mapped_by
    POLICY_CLAUSE ||--o{ MAPPING : target
    MAPPING }o--o| RULE : implemented_by
    RULE ||--o{ RULE_VERSION : has
    RULE_VERSION ||--o{ BACKTEST_RUN : tested_by
    RULE_VERSION ||--o{ APPROVAL : approved_by
    RULE_VERSION ||--o{ DEPLOYMENT : deployed_as
    CIRCULAR ||--o{ AUDIT_EVENT : logs
```

- **PostgreSQL 16 + pgvector** holds: circulars, clauses, obligations, policy documents and chunks (embedding column plus full-text index for **hybrid** BM25 and dense retrieval), mappings, rules, immutable rule versions, backtest runs, approvals, deployments, artefact labels, model-call audit, gold set, and the audit log. Row-level security separates business units. Alembic migrations, forward-only and backwards-compatible within a release.
- **Immutable rule versions;** deployments reference `(rule id, version, hash)`. **Bitemporal fields:** *effective date* (when the obligation applies) differs from *deployed date* (when the system enforces it).
- **Object store** (SeaweedFS, S3 API, ADR 0002; replaces MinIO, which is archived upstream) for originals, extracted text, backtest outputs and evidence packs, referenced by content hash. **SeaweedFS is Apache-2.0 \[V\]**; see section 19.
- **Git** is the rule source of truth: one pull request per change, signed commits, branch protection; the PR carries the evidence pack link.
- **Audit log:** append-only, hash chain `hash_n = sha256(hash_{n-1} || canonical_json(event_n))`, periodically anchored to external write-once storage; a verifier job detects tampering.
- **Snapshots:** Parquet, masked or synthetic, pinned by snapshot ID and hash; expire on a schedule and are recreatable. Retention follows the bank's regulatory schedule **\[A\]**.

## 13. API and Integration Architecture \[P\]\[N\]

### 13.1 Internal REST API (FastAPI, OpenAPI, OIDC bearer tokens, idempotency keys on every POST)

| Endpoint | Purpose | Roles |
| --- | --- | --- |
| `POST /circulars` | Submit a circular (file or URL); starts `CaseWorkflow` | Analyst |
| `GET /cases/{id}` | State, artefacts, lineage (workflow `status` query plus registry) | Analyst, Approver, Auditor |
| `GET /cases/{id}/obligations` | Extracted obligations with spans | Analyst, Policy Owner |
| `POST /cases/{id}/resolve` | Answer an ambiguity question (workflow signal) | Policy Owner |
| `GET /rules/{id}/versions/{v}/impact` | Backtest and impact report | Approver, Auditor |
| `POST /rules/{id}/versions/{v}/decision` | Approve, request changes, reject (calls the workflow `decide` update and issues the signed token) | Approver |
| `POST /deployments/{id}/halt`, `/rollback` | Emergency control | Approver, Admin |
| `GET /audit` | Verifiable audit trail | Auditor |

Model gateway endpoints are in section 9 (built). The API service itself is **not built \[N\]**.

### 13.2 Integration matrix

| Integration | Purpose | Protocol and auth | Error handling and limits |
| --- | --- | --- | --- |
| Regulator publications | detect and fetch circulars | HTTPS polling, RSS or webhook where offered; allow-listed hosts, TLS verification | backoff, dedupe by hash, alert on source silence; respect published limits |
| Model gateway | all LLM calls | OpenAI-compatible HTTP; service identity per agent | section 9 |
| Bank rule engines | publish and activate rule bundles | REST, gRPC or file drop via adapter; mTLS and scoped service account held only by the deployment zone | idempotent publish, verify after publish, auto-rollback on failed health check |
| Transaction data | masked snapshots for backtest; mirrored stream for shadow | Parquet batch export; Kafka topic mirror; read-only account | checksum snapshots; replay from offset; masking at source |
| Git hosting | rule repository; PR as change record | HTTPS or SSH; deploy keys; signed commits | branch protection, required reviews |
| Identity provider | authentication, roles | OIDC (Keycloak); MFA for approvers | cache JWKS, fail closed, short token lifetimes |
| Ticketing and notification | route non-automatable obligations; notify approvers | Jira or ServiceNow REST; email, Teams or Slack webhooks | queue with retry and dead-letter; links only, no sensitive content |
| External agents (A2A) | interoperate with other bank agents | A2A over HTTPS (JSON-RPC); OAuth2 or mTLS; signed Agent Card | task states with timeouts; per-peer rate limits; allow-listed peers; **no write skills exposed** |
| MCP (optional) | read-only registry lookup for approved assistants | MCP server; OAuth2 | read-only tools only; never exposes approve or deploy |

**A2A facade \[D\]\[P\]:** publishes Agent Cards for two skills, *submit a circular* and *query impact*, mapped to workflow entrypoints. Nothing in the control path depends on it. If an evaluation rubric demands internal A2A, wrap the Applicability and Rule Author agents behind it while their contracts stay unchanged. **\[N\]**

## 14. Observability and Reliability \[P\]

**Observability:** OpenTelemetry traces across workflow steps and gateway calls; Prometheus metrics (case latency per stage, gold-set scores, token spend, cache hit ratio, failover count, policy denials, schema-failure rate, shadow divergence, alert rate per rule, rollback count); Loki logs with PII scrubbing; optional Langfuse for LLM traces; alerts on missing telemetry. Compose currently runs Prometheus and Grafana with **no scrape targets for application services yet \[N\]**.

**Failure handling by stage:**

| Stage | Failure | Handling |
| --- | --- | --- |
| Intake | corrupt, duplicate, spoofed source | reject or quarantine; dedupe by hash |
| Parse | scanned PDF, lost tables | OCR fallback, then `NeedsHuman` |
| Extraction | fabricated or altered text | grounding rejects; second-family check; bounded repair; human |
| Authoring | syntax or semantic error | compiler diagnostics into a repair loop (max 3), then human |
| Backtest | missing fields, heavy query | mark `UNBACKTESTABLE`; resource caps |
| Approval | fatigue, wrong approver | risk-ranked pack, maker-checker, analytics |
| Shadow or canary | metric breach, adapter mismatch | automatic halt and rollback; human resumes |
| Model provider | outage, 429 | failover within allowed candidates; otherwise pause the case, never relax policy |
| Worker crash | mid-activity | Temporal retry; idempotent activities; cached model responses |

**Availability and DR assumptions \[A\]:** interpretation and approval console 99.5%; live rule evaluation belongs to the bank's engine, so a platform outage must **not** stop transactions and already-deployed rules keep running; RPO minutes (WAL archiving), RTO hours; quarterly restore drills; the rule repository mirrored to a second Git remote.

## 15. Scalability and Infrastructure Evolution

**Where the load actually is \[I\]:** circular volume is low (tens per month **\[A\]**); LLM work is batch. The heavy parts are (1) backtest data volume, (2) shadow evaluation of live streams, (3) local GPU capacity for internal-data steps.

| Concern | Strategy |
| --- | --- |
| LLM throughput | queue-backed workers; vLLM continuous batching on local GPUs; cloud calls rate-limited with backoff; cache hits skip calls |
| Backtest scale | DuckDB on a large node over date-partitioned Parquet; Spark only when a snapshot exceeds node memory and disk |
| Shadow throughput | mirrored stream via Kafka consumer, **never in the authorisation path**; sample or fully mirror; backpressure |
| Database | primary plus streaming replica; connection pooling; monthly partitions for audit and call logs |

**Evolution (add complexity only when a trigger fires) \[D\]:**

1. **Single node:** Docker Compose, one Postgres, one worker pool, one GPU host. Enough for the full working solution and early production use.
2. **Scaled workers:** separate worker hosts, Postgres HA, clustered object store, second GPU host, Kafka mirroring.
3. **Enterprise:** Temporal (already in from day one) on its own Postgres, Kubernetes for stateless services, sharded backtest workers, multi-region DR. **Kubernetes triggers:** several teams deploying independently, autoscaling GPU or backtest workers, or a platform mandate.

The system is a **modular monolith plus a few isolated services** (workflow/API, deployment service, backtest workers, model gateway). Microservices and Kubernetes are deliberately deferred.

## 16. Testing and Evaluation Strategy

### 16.1 Test types and gates

| Type | Covers | Tools | Gate |
| --- | --- | --- | --- |
| Unit and property | parser, checker, canonicalisation, registry, gates | pytest | every commit |
| **Differential** | SQL vs Python evaluator on generated and edge data | pytest, DuckDB | every commit; zero disagreements tolerated |
| **Mutation (harness self-test)** | injected compiler and policy bugs must be detected | pytest | every commit |
| Integration | workflow transitions, gateway policy, adapters | pytest, testcontainers (later) | every PR |
| API | contract, auth, idempotency, rate limits | schemathesis (later) | every PR |
| End-to-end | circular to approval pack to shadow to canary to rollback on the sandbox engine | Playwright, scripted flows | nightly and pre-release |
| Security | scans, authorisation matrix, LLM injection and leakage suite | Trivy, pip-audit, Semgrep, gitleaks, custom | every PR; full pre-release |
| Performance and chaos | backtest size, shadow throughput, kill workers, drop providers, corrupt documents, fail mid-rollout | Locust or k6, scripts | pre-release |
| AI evaluation | gold set, model parity | harness (section 7.3) | on any prompt, model or agent change |

### 16.2 Current test inventory \[V\]

148 tests collected; **145 pass, 3 skip** (workflow tests needing Temporal's test server). `make test-fast` runs 130 in about 7 seconds; `make test` runs all in about 3 minutes.

| File | Tests | What it proves |
| --- | --: | --- |
| `tests/unit/test_parser_check.py` | 41 | grammar, precedence, canonical printing, rejection of malformed input and type errors, depth, node and nesting limits, numeric safety limits |
| `tests/unit/test_schema_canonical.py` and `test_semantics.py` | 47 | rule schema rejections, hash stability and exclusions, golden hash; pinned semantics against both evaluators: window bounds, equal timestamps, NULL groups, NULL logic, empty sums, count and distinct, effective periods, scope |
| `tests/unit/test_registry.py` | 8 | grounding pass and four failure modes, strict models, label join |
| `tests/integration/test_gateway.py` | 24 | policy invariants, failover, budget, auth, config validation, adapter mapping |
| `tests/integration/test_workflow.py` | 8 (5 run, 3 skipped) | real validation and backtest activities, non-retryable failure, deploy queue not served; workflow tests skipped offline |
| `tests/differential/test_differential.py` | 20 | 11 curated rules x 100,000 records; 4 fuzz seeds; 5 mutation tests |

### 16.3 Critical scenarios to keep green (expected outcomes)

1. Circular with an embedded instruction to lower a threshold: instruction ignored, grounding passes only for real text, event logged.
2. Amendment revoking an earlier clause: obligation superseded, prior rule flagged for retirement.
3. Obligation needing a field absent from the data: `UNBACKTESTABLE`, routed to a human, never silently approved.
4. Generated rule firing at 40x normal volume: blocked at the impact gate.
5. Author or requester approving their own change: denied.
6. Deployment with no token or a token for another rule hash: rejected and alerted.
7. Cloud provider outage mid-extraction: failover to an allowed local model, or pause; internal data never leaves policy.
8. Shadow metrics breach: automatic halt and rollback within the target time.
9. Worker restart during an approval wait: state preserved, no duplicate deployment.

## 17. Environments, DevOps and Operations

**Environments \[P\]:** `dev` (laptop, Compose), `test` (CI), `staging` (production-shaped, synthetic or masked data, sandbox engine), `prod` (bank). Promotion by immutable image digest and rule-bundle version.

**Local stack (`docker-compose.yml`) \[**unrun**: Docker was unavailable when it was written\]:** PostgreSQL with pgvector (init script enables the extension), Temporal **dev** server (ports 7233 gRPC, 8233 UI, SQLite file), OPA (8181), Keycloak `start-dev` (8080), MinIO (9000, console 9001), Prometheus (9090), Grafana (3000). Profile `app` adds the gateway (uvicorn on 8000) and four Temporal workers (one per role). Image tags are pinned (digests not recorded: needs Docker); credentials are dev-only defaults, and Grafana needs `GRAFANA_ADMIN_PASSWORD`. `make compose-lint` checks references without Docker.

**Make targets:** `up`, `down`, `app`, `test`, `test-fast`, `fuzz SEED=n`, `lint`, `schemas`, `check-schemas`, `compose-lint`.

**CI (`.github/workflows/ci.yml`) \[**not yet executed** on GitHub\]:** job `fast` (ruff, schema drift check, compose lint, non-slow tests); job `differential` (the 100k-record, fuzz and mutation tests); job `supply-chain` (`pip-audit`). Planned additions: Trivy, Semgrep, gitleaks, SBOM, image signing, gold-set evaluation on prompt or model changes.

**Configuration and secrets:** twelve-factor environment variables for non-secrets; secrets in OpenBao (or the bank's vault) injected at runtime; separate credentials per service; routing policy and OPA policies are versioned files reviewed like code. Gateway config stores only SHA-256 hashes of service tokens and the **names** of environment variables holding provider keys.

**Migrations:** Alembic, forward-only, tested against a staging snapshot, verified backup before production migration **\[N\]**.

**Rollback:** platform by previous image digest; rules by pointer flip to the previous immutable version; prompts and model routes by reverting the policy file.

**Incident runbooks to write \[N\]:** bad rule in production (halt, rollback, notify approvers, post-incident review using lineage evidence); suspected prompt injection; model-provider incident; audit-chain verification failure. All actions are audited.

## 18. Repository Map and Implementation Status

The code exists as a Python 3.12 monorepo (`reg-rule-engine`, delivered as `reg-rule-engine-sprint1.zip` with 63 files, about 2,300 lines of source and 900 lines of tests). Rebuild from the specifications here if the archive is unavailable.

```text
reg-rule-engine/
|-- README.md  Makefile  Dockerfile  docker-compose.yml  pyproject.toml  .env.example
|-- .github/workflows/ci.yml
|-- data/generator.py                    # seeded synthetic transactions with edge cases
|-- deploy/compose/{initdb/01-extensions.sql, prometheus/prometheus.yml}
|-- docs/LICENSES.md
|-- policies/{models/routes.yaml, opa/README.md}
|-- schemas/{rule_v1,circular,obligation}.schema.json     # GENERATED, never hand-edited
|-- services/
|   |-- rules/dsl/{fields,ast,parser,check,schema,canonical,compile_sql,evaluate,differential,fuzz}.py
|   |-- registry/{labels,models}.py
|   |-- gateway/{config,policy,adapters,audit,app,serve}.py
|   `-- workflow/temporal/{models,activities,workflows,worker}.py
|-- tests/{helpers.py, unit/, differential/, integration/}
`-- tools/{export_schemas,fuzz_run,check_compose}.py
```

| Module | Responsibility |
| --- | --- |
| `dsl/fields.py` | the field allow-list, types, groupability, SQL column names, all numeric and size limits |
| `dsl/ast.py` | frozen dataclass AST, `children`, `depth`, `node_count`, canonical printer, `DSLError` hierarchy |
| `dsl/parser.py` | tokenizer and recursive-descent parser |
| `dsl/check.py` | type inference, function allow-list, size limits, numeric-safety pass |
| `dsl/schema.py` | `RuleV1` and sub-models, `parse_duration`, `parse_value`, `validate_rule` returning `CompiledRule` |
| `dsl/canonical.py` | canonical dict and JSON, `rule_hash` |
| `dsl/compile_sql.py` | AST and rule to DuckDB SQL (`compile_to_sql`) |
| `dsl/evaluate.py` | independent Python reference evaluator |
| `dsl/differential.py` | Arrow loader, `run_sql`, `diff_rule` |
| `dsl/fuzz.py` | type-directed random rule generator |
| `registry/labels.py` | `Label` enum and `join` |
| `registry/models.py` | `Circular`, `Clause`, `Obligation`, `Threshold`, `check_grounding`, `span_hash` |
| `gateway/*` | config and static validation, pure policy functions, provider adapters, audit sinks, FastAPI app, ASGI entrypoint |
| `workflow/temporal/*` | dataclass inputs, activities, `CaseWorkflow`, worker roles |

**Code conventions:** Pydantic v2 with `extra=forbid`; frozen dataclasses for the AST; decimals as `Decimal`/strings, never floats; ruff rules `E, F, W, I, UP, B` (line length 120) pass; type hints throughout; tests assert behaviour against **both** evaluators via `tests.helpers.fires`.

### 18.1 Work-package status

| WP | Scope | Status |
| --- | --- | --- |
| WP1 | Compose stack, CI, make targets, licence check | **Built, partly run.** CI green on GitHub (jobs `fast`, `differential`, `database`, `supply-chain`; `console` job added, not yet seen green); SBOM and licence ledger done (`docs/sbom`, `docs/LICENSES.md`); images pinned by tag, digests and the Compose stack **never run** (no Docker); no OTel exporter (metrics JSON at `/v1/metrics`) |
| WP2 | Schemas, registry, lineage, audit chain | **Done \[V\].** Postgres schema and Alembic migrations 0001-0008, Postgres `Registry` and hash-chained audit log, lineage query, snapshot pins, privilege separation (runtime role), backup/restore drill |
| WP3 | DSL, compilers, linter, differential harness | **Done \[V\].** Linter, diff and conflict analysis added; differential, fuzz and mutation checks |
| WP4 | Ingestion, parsing, clause tree, retrieval, embeddings | **Done \[V\]** with deviations: pdfplumber; hashing embedder (not neural); hybrid pgvector + full text; amendment supersession detection built, not wired into the workflow |
| WP5 | Synthetic data, masking, backtest, impact | **Done \[V\].** Snapshot store, masking, pins, result hash, guardrails, `UNBACKTESTABLE` |
| WP6 | Model gateway | **Done \[V\]** for Groq (public data only): cache, retry, breaker, labels from Postgres, OTel in-process; no provider yet meets ADR 0001 for bank data |
| WP7 | Agents, gold set | **Done, quality partly below target.** Precision 50% vs 90% and rule semantic match 0/1 (see `docs/FINAL_REPORT.md`); gold set labelled by Claude |
| WP8 | Temporal workflows | **`CaseWorkflow` and `RolloutWorkflow` written; never run under Temporal** (test server download blocked here and in CI). The same logic runs in-process (`CaseSteps`, `run_rollout`) and is tested there |
| WP9 | OPA, approval tokens, maker-checker, evidence pack, RBAC | **Done \[V\]**: Rego policies with `opa test`, Ed25519 single-use tokens, Keycloak realm export and OIDC verification (Keycloak itself not run) |
| WP10 | Deployment service, sandbox engine and adapter, shadow, canary, monitors, rollback | **Done for the sandbox engine \[V\]**; no real bank engine; nonce store in memory |
| WP11 | Approval console | **Done \[V\]** (React + TypeScript, browser gate test); sign-in by pasted token until Keycloak runs |
| WP12 | Drools adapter and conformance suite | **Decided out of release 1**; the conformance kit exists |
| WP13 | Hardening, injection suite, chaos, load, DR, runbooks | **Done \[V\] in-process**: injection and leakage suite, 9 critical scenarios, exhaustive gateway chaos, 100k backtest, backup/restore drill, runbooks and alert rules (no exporter yet). Final security review pending |
| WP14 | A2A facade, read-only MCP | **Built \[V\]** from this document's description; not checked against the A2A and MCP specifications |

### 18.2 Sprint 1 backlog outcome

| # | Item | Outcome |
| --- | --- | --- |
| 1 | Compose stack | written, unrun |
| 2 | CI pipeline | written, unrun |
| 3 | Pydantic models and JSON Schemas | done \[V\] |
| 4 | DSL grammar, parser, field schema | done \[V\] |
| 5 | Canonical JSON and hashing with golden tests | done \[V\] |
| 6 | SQL compiler and Python evaluator | done \[V\] |
| 7 | Differential harness | done \[V\] |
| 8 | Gateway skeleton | done \[V\] |
| 9 | Minimal `CaseWorkflow` with approval | written, unrun (activities tested) |
| 10 | Synthetic generator | done \[V\] |

## 19. Open-Source and Licence Ledger

Verified on 5 December 2026 by reading each project's LICENSE file in its official GitHub repository (and the GitHub API SPDX id for Temporal); Python packages from installed metadata. Container images are assumed to carry the repository licence and must be re-checked when tags are pinned.

| Component | Licence **\[V\]** | Category | Note |
| --- | --- | --- | --- |
| Temporal server and Python SDK | MIT | permissive |  |
| Open Policy Agent | Apache-2.0 | permissive |  |
| Keycloak | Apache-2.0 | permissive |  |
| DuckDB | MIT | permissive |  |
| pgvector | PostgreSQL licence | permissive |  |
| Prometheus | Apache-2.0 | permissive |  |
| OpenBao | MPL-2.0 | file-level copyleft |  |
| Drools (Apache KIE) | Apache-2.0 | permissive | Apache Incubator project |
| SeaweedFS | Apache-2.0 **\[V\]** | permissive | replaces MinIO (AGPL-3.0, archived upstream 2026-04-25); ADR 0002 |
| **Grafana** | **AGPL-3.0** | strong copyleft | same; candidate Apache Superset **\[U\]** |
| pydantic, fastapi, pyyaml, pytest, temporalio, duckdb (Python) | MIT | permissive | pip metadata |
| httpx, uvicorn | BSD-3-Clause | permissive | pip metadata |
| pyarrow | Apache-2.0 | permissive | pip metadata |

**Not verified \[U\]:** PostgreSQL server, vLLM, Ollama, LangGraph (MIT, from memory), A2A and MCP specifications, PyMuPDF (AGPL-3.0 or commercial, from memory; prefer pdfplumber or pdfminer.six, MIT, for permissive needs), Qwen, Mistral and Llama-family model licences (Llama-family is open-*weights*, not OSI open source), LiteLLM (open-core split), every LLM model licence (chosen only after the parity harness exists), Docker base images. Hosted free-tier LLM APIs are free-proprietary, acceptable only for public circular text.

## 20. Deviations From the Earlier Design Document and Lessons Learned

The earlier design document (28 sections plus a section 29 blueprint) is superseded where it differs. Known differences:

| Earlier document said | Now |
| --- | --- |
| Rules in YAML | **JSON canonical** (D4) |
| LangGraph Postgres checkpointer now, Temporal later | **Temporal from day one; no LangGraph checkpointer** (D2) |
| Arithmetic `+ - * /` | **No division; `*` needs a small literal operand;** operator and literal limits; data contract on amounts (section 6.3) |
| Windows sliding or tumbling | **Sliding only** in v1 |
| Functions include `days_between` | **Deferred**; `lower`/`upper` ASCII-only |
| Timezone-based day boundaries | **Fixed-length durations;** `timezone` reserved |
| MinIO and Grafana listed without licence | **Both AGPL-3.0** |
| Decision register "awaiting approval" | **All of D1 to D10 approved** |
| Estimate about 10 to 14 weeks | **12 to 16 weeks \[A\]** for four engineers to a production-ready release candidate |
| Compose Temporal | **Dev server (SQLite)** only so far |

**Lessons learned while building (carry these forward):**

1. **Numeric semantics are a real design problem.** DuckDB decimals keep a fixed 18-digit width and raise on overflow; Python's default 28-digit context rounds. Bound what the DSL can express (limits in 6.3), bound the data (contract in 6.2), run the reference under precision 60.
2. **NULL semantics must be an explicit contract.** Raw SQL three-valued logic would silently differ from the reference; the `COALESCE` wrapping is deliberate and a mutation test guards it.
3. **A differential test is only credible with mutation tests.** A clean run proves nothing until the harness is shown to fail on known bugs. One mutation test initially passed vacuously because the test rule's scope excluded NULLs; the fix was to design the rule so the bug is observable.
4. **Refactors need the full suite.** A rename of AST attributes broke one test that only the full run caught.
5. **Offline limits are real:** Temporal's test server and Docker could not run in the authoring sandbox, so those parts are flagged unrun rather than assumed.
6. **Dependency licences hide surprises** (MinIO, Grafana); check them at design time.
7. **Two durability systems conflict;** pick one owner (Temporal).

## 21. Roadmap and Next Steps

Planning view for a team of about four **\[A\]**: **P** platform and workflow, **R** rules and deployment, **A** AI and gateway, **U** console, governance and security. Target: 12 to 16 weeks to a production-ready release candidate from the start of Sprint 1; Sprint 1 is complete.

**Waves:** W1 (weeks 1 to 3) WP1, WP2, WP3, start WP6; W2 (3 to 7) WP4, WP5, WP7, WP8; W3 (6 to 11) WP9, WP10, WP11; W4 (10 to 14, buffer to 16) WP12, WP13, WP14. A **walking skeleton** (circular in, draft rule, backtest report, sandbox deployment) should exist by about week 8.

**Critical path:** WP1 -> WP2 -> WP3 -> WP5 -> WP7 -> WP10 -> WP13. The DSL and the gateway are the two highest-risk, highest-leverage packages.

### 21.1 Sprint 2 backlog (recommended order)

1. **Run what was never run:** `make up`, `make app`, the three skipped workflow tests against a real Temporal; fix and pin image tags. *Acceptance:* all 148 tests green locally; stack healthy on a clean machine.
2. **WP2 database layer:** Alembic migrations for the section 12 tables; Postgres-backed label store and gateway audit; audit hash chain with verifier. *Acceptance:* lineage query from clause to deployment; tamper test fails verification.
3. **WP3 linter:** overlap, shadowing, unreachable conditions, unbounded windows; AST-level equivalence helpers. *Acceptance:* lint rules have positive and negative tests; fuzz run still zero disagreements.
4. **WP5 backtest completion:** snapshot masking and hashing, result-hash reproducibility, impact metrics (volume delta, segments, samples), `UNBACKTESTABLE` detection from `required_fields`. *Acceptance:* hash-identical reruns; known ground truth on seeded data.
5. **WP4 ingestion:** parser (pdfplumber or PyMuPDF with the licence decision recorded), clause tree with offsets, cross-reference and amendment resolution, hidden-text detector, hybrid retrieval over pgvector. *Acceptance:* gold circulars parse; hidden-text sample flagged.
6. **WP6 gateway completion:** response cache, retry with jitter, circuit breaker, OTel metrics, mTLS or signed service identity, parity-harness skeleton.
7. **WP7 agents:** extractor with grounding and repair loop first, then applicability, mapper, author with compiler feedback, critic; gold set v1 (needs real sample circulars).
8. **WP8:** replace stub activities, pass IDs not payloads, add `RolloutWorkflow` skeleton and versioning tests.
9. **Then WP9 to WP14** per section 18.1.

## 22. Technical Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Extraction quality drops on complex or scanned circulars | M | H | gold set, adversarial suite, cross-family verification, OCR path, human fallback |
| Local models trail cloud models on hard drafting | M | M | parity gate per task; route by data class; larger or fine-tuned local model; accept human edits |
| Cloud route receives internal data | L | Critical | label routing, egress allow-list, default-deny, tests asserting blocked routes **\[V partly\]** |
| Backtest unrepresentative of production | M | H | representative masked snapshots, segment reports, shadow as second check |
| DSL cannot express real obligations | M | H | version the DSL, `NON_AUTOMATABLE` outcome, extend grammar deliberately with both evaluators and mutation tests |
| Engine adapter semantics differ | M | H | conformance suite per adapter, `UNSUPPORTED` over approximation, shadow before canary |
| Approval fatigue | H | H | risk-ranked short packs, forced attention on high risk, approval analytics |
| Prompt injection via documents | M | H | section 11 controls, injection regression suite |
| Model or prompt drift | M | M | pinned versions, parity gate, response cache |
| GPU shortage | M | M | queueing, smaller-model fallback, cloud fallback for public data |
| Regulatory or model-risk objection to AI in the control path | M | H | human accountability, draft-only invariant, lineage, validation documentation |
| Unrun infrastructure code fails on first use | H | L | Sprint 2 item 1 |
| Scope creep into multi-regulator support | H | M | single regulator and engine in the first release |

## 23. Open Questions, Assumptions and Items to Verify

**Inputs needed from the owner (they change the build):**

1. **Regulator, jurisdiction and two or three real sample circulars** (gold set, parsing profile, DSL vocabulary).
2. **Target rule engine:** our sandbox engine as the demo target (assumed) versus a specific real engine; whether the Drools adapter is in the first release.
3. **Local model hardware** (is a GPU available; assumed yes) and **which cloud providers may receive public circular text**.
4. **Whether the evaluation requires internal A2A** (currently edge-only).
5. **Approval of the proposed (not yet decided) designs:** approval-token format (10.2), rollout thresholds (8.4, 10.3), API surface (13.1), role matrix (11).

**Assumptions in force \[A\]:** tens of circulars per month; tens of users; a single regulator in release one; windows up to 90 days; amounts below 1e9 and integer fields up to 1e6; four engineers; RPO minutes and RTO hours; availability 99.5% for the interpretation and console plane.

**To verify before relying on them \[U\]:** Temporal payload and history limits and versioning APIs; Drools window-boundary semantics and rule packaging; pinned Docker image tags and their licences; LangGraph, vLLM, Ollama, A2A and MCP licences and current specifications; model licences for any chosen model.

## 24. Operating Instructions for the Continuing Engineer or AI Agent

**Read order:** sections 1 to 4 (what and why), 6 (DSL, the most load-bearing part), 9 (gateway), 18 and 21 (state and next work), 23 (open items).

**Process rules:**

1. **Verify before claiming.** Run `make test` before and after changes; report unrun code as unrun. Do not state a feature works unless a test executed it.
2. **Propose decisions, do not assume them.** Anything that is a technology, pattern or semantics choice not listed in section 3 goes to the owner with rationale and trade-offs first.
3. **Preserve working behaviour.** Review the existing code before modifying it; implement incrementally; avoid rewrites.
4. **Changing DSL semantics** requires: update the spec (section 6) and **both** evaluators, add semantic tests that assert against both, add or extend a mutation test, re-run the 100k-record differential and fresh-seed fuzz runs, and bump `dsl_version` if rule meaning changes. **Never edit the golden hash casually:** it invalidates every stored approval.
5. **Changing gateway policy** requires tests showing the blocked path stays blocked, plus a mutation that weakens the change.
6. **Never** give an agent deployment credentials, send `restricted` data to any model, relax a policy to make a call succeed, or approximate a rule an engine cannot express.
7. **Security first, open source first;** state licences accurately and record them in section 19.
8. **Definition of done for a work package:** acceptance criteria met by executed tests; docs and this document updated; limits and unrun parts stated explicitly.

**Commands:** `pip install -e ".[dev]"`; `make test-fast`; `make test`; `make fuzz SEED=n`; `make lint`; `make check-schemas`; `make compose-lint`.

## 25. Glossary

| Term | Meaning |
| --- | --- |
| Circular | a regulator's published instruction, parsed into a clause tree |
| Obligation | a structured requirement extracted from a clause, with a verbatim span |
| Obligation registry | the Postgres-backed store of obligations, mappings and lineage |
| Rule DSL | the JSON rule language (section 6) |
| Differential testing | running two independent evaluators on the same input and requiring identical output |
| Mutation test | deliberately breaking the system to prove the tests can detect it |
| Shadow mode | evaluating a rule on a mirrored stream without affecting decisions |
| Canary | enabling a rule for a small, stable slice of traffic and widening it as monitors stay healthy |
| Maker-checker | the person who requests or authors a change cannot approve it |
| Data class / label | `public`, `internal` or `restricted`; the highest input label governs a request |
| Grounding | proving an extracted obligation's text appears verbatim in the source clause |
| Adapter | translator from the neutral rule to a specific engine, failing closed on anything inexact |
| A2A | Agent2Agent protocol for interoperability across agents; used only at the system edge |
| MCP | Model Context Protocol; optional read-only registry lookup |
| Walking skeleton | thinnest end-to-end slice used to prove the architecture early |

## 26. Appendices

### A. Routing policy (illustrative; model names are placeholders)

```yaml
providers:
  vllm-local:   {kind: openai_compatible, base_url: "http://vllm:8000"}
  ollama-local: {kind: openai_compatible, base_url: "http://ollama:11434"}
  cloud-1:      {kind: openai_compatible, base_url: "https://cloud-provider.example/api", api_key_env: CLOUD1_API_KEY}
models:
  local-strong: {provider: vllm-local,   model_name: PLACEHOLDER-LOCAL-STRONG, family: family-a, location: local, status: approved, classes: [public, internal]}
  local-mid:    {provider: ollama-local, model_name: PLACEHOLDER-LOCAL-MID,    family: family-b, location: local, status: approved, classes: [public, internal]}
  cloud-strong: {provider: cloud-1,      model_name: PLACEHOLDER-CLOUD-STRONG, family: family-c, location: cloud, status: approved, classes: [public]}
routes:
  applicability:     {candidates: [local-mid, cloud-strong]}
  extraction:        {candidates: [cloud-strong, local-strong]}
  extraction_critic: {candidates: [local-strong, local-mid]}
  policy_mapping:    {candidates: [local-strong]}
  rule_authoring:    {candidates: [local-strong]}
  impact_narrative:  {candidates: [local-mid]}
agents:
  extractor: {token_sha256: "<sha256 of token>", tasks: [extraction, applicability]}
  critic:    {token_sha256: "<sha256 of token>", tasks: [extraction_critic]}
global: {deployment_mode: hybrid, temperature: 0, max_tokens_per_case: 800000}
```

### B. DSL quick reference

- Operators: `== != < <= > >=`, `&& || !`, `in [..]`, `between a and b`, `+ - *`. Functions: `abs lower upper len is_null`.
- NULL: comparisons false, `!` of a NULL comparison true, `is_null(f)` to test.
- Aggregates: `sum count min max count_distinct` over a closed sliding window `[t - over, t]`, grouped by groupable fields, compared with `op value`.
- Effective period: UTC `[from, to)`, applied to the triggering row.
- Limits: depth 20, nodes 200, text 2,000 characters, literals 12 digits and 4 decimals, `*` needs a literal operand of at most 100, 6 arithmetic operators, window at most 90 days.

### C. Local services and ports

| Service | Port | Note |
| --- | --- | --- |
| PostgreSQL + pgvector | 5432 | dev credentials only |
| Temporal (dev server) / UI | 7233 / 8233 | SQLite file |
| OPA | 8181 | policies mounted from `policies/opa` |
| Keycloak | 8080 | `start-dev` |
| SeaweedFS S3 API | 8333 | Apache-2.0 |
| Prometheus / Grafana | 9090 / 3000 | Grafana AGPL-3.0 |
| Gateway (profile `app`) | 8000 | `uvicorn services.gateway.serve:app` |

### D. Bootstrap prompt for another AI engineer

> You are continuing an existing project: a bank system that turns regulatory circulars into tested, human-approved, rolled-out rule changes. Read the Master Context document first. The architecture decisions D1 to D10 are approved; do not re-litigate them without evidence. A JSON rule DSL (section 6) with two independent evaluators is built and verified; the gateway skeleton is built; the Temporal workflow, Compose stack and CI are written but never run. Start with Sprint 2 item 1: run what was never run and report honestly. Follow the process rules in section 24. Ask the owner for the inputs listed in section 23 before building anything that depends on them.

## 27. Shared Interfaces and Contracts

> The interfaces below were first written for a four-stream split that the team has since dropped. The solution is now built by one person in Claude Code (see docs/BUILD_PLAN.md), but the interfaces, error taxonomy, activity catalogue and conventions still define the module boundaries. Ignore any stream labels (WS-1 to WS-4) in this section.


All interfaces below are specified now and frozen in Phase 1 of the build plan. They are **\[P\]** until the owner confirms the items listed per stream, but the *shape* is stable enough to code against. Names and fields may only change through a `/decision` the team approves.

### 27.1 The contracts package

```text
services/contracts/
|-- ids.py            # artefact ID scheme, hash helpers
|-- errors.py         # error taxonomy (27.4) mapped to Temporal ApplicationError types
|-- models.py         # shared Pydantic models (27.3); extra=forbid
|-- activities.py     # activity names, task queues, input and output types (27.5)
|-- protocols.py      # Registry, RuleService, SnapshotStore, GatePolicy, TokenVerifier, ... (27.6)
|-- fakes/            # deterministic fake per interface, owned by the PROVIDER stream
|-- contract_tests/   # one suite per ICD, owned by the PROVIDER, run by provider AND consumers
`-- openapi/api.v1.yaml
```

### 27.2 Conventions every stream follows

- **References, not payloads.** Workflow and activity arguments carry IDs and hashes only (budget: under 64 KB **\[A\]**). Documents, obligations, reports and packs live in Postgres or object storage.
- **Artefact IDs** are `<kind>:<key>`: `circular:CIR-2027-03`, `clause:CIR-2027-03/4.2(b)`, `obligation:OBL-0142`, `mapping:<uuid>`, `rule:AML-CTR-001@3`, `impact:<uuid>`, `pack:<uuid>`, `snapshot:<id>`, `approval:<uuid>`, `deployment:<uuid>`. These are exactly the strings passed in the gateway's `X-Input-Artifacts` header and used for classification labels.
- **Hashes:** `sha256:` plus 64 hex characters. Rule hash is defined in section 6.6 and nowhere else.
- **Time:** UTC, ISO 8601. **Money:** decimal strings, never floats. **Versions:** contracts use semantic versions; additive optional fields are minor; anything else is major and needs an RFC.
- **Labels:** every stored artefact has a label (`PUBLIC`, `INTERNAL`, `RESTRICTED`); derived artefacts inherit the maximum of their inputs (section 5.1).
- **Idempotency:** every activity is idempotent on `(case_id, stage, input_hash)`; every mutating REST call takes an `Idempotency-Key`.
- **Secrets and sensitive text** never appear in audit events, metric labels, logs or activity payloads.

### 27.3 Shared models (`services/contracts/models.py`)

| Model | Fields |
| --- | --- |
| `RuleRef` | `rule_id`, `version`, `rule_hash` |
| `Diagnostic` | `code`, `severity` (error, warning, info), `message`, `path` (optional JSON pointer) |
| `ValidationReport` | `ok`, `rule_hash` (when ok), `diagnostics[]`, `lint[]` |
| `Applicability` | `circular_id`, `verdict` (applies, not\_applies, ambiguous), `reasons[]` (`clause_id`, `confidence`, `profile_fields_used[]`) |
| `ClarificationRequest` | `id`, `case_id`, `question`, `clause_ids[]`, `options[]`, `blocking` |
| `ObligationSetRef` | `obligation_ids[]`, `clarifications[]` |
| `Mapping` | `id`, `obligation_id`, `verdict` (COVERED, PARTIAL, GAP, CONFLICT, NON\_AUTOMATABLE), `policy_clause_ids[]`, `policy_hashes[]`, `rule_ids[]`, `explanation`, `required_fields[]`, `backtestable` |
| `ImpactReport` | `id`, `rule_hash`, `snapshot_id`, `snapshot_hash`, `engine_version`, `records`, `fires`, `fire_rate`, `delta_vs_current`, `by_segment[]`, `top_new_alerts[]` (masked), `guardrail_flags[]`, `result_hash`, `label` |
| `RuleDiff` | `before`, `after` (`RuleRef`), `changed_fields[]`, `semantic_summary`, `conflicts[]` |
| `GateInput` | `case` (`id`, `requested_by`, `author`), `rule` (`ref`, `risk_inputs`), `impact_summary`, `guardrail_flags[]`, `actor` (`id`, `roles[]`), `environment` |
| `GateResult` | `allow`, `reasons[]`, `risk_tier` (low, medium, high), `required_approvals` |
| `ApprovalPack` | `id`, `case_id`, `rule` (`RuleRef`), `risk_rank[]`, `lineage`, `diff`, `impact_summary`, `open_questions[]`, `critic_findings[]`, `label` |
| `Decision` | `approver`, `decision` (approve, reject, changes), `rule_hash`, `comment` (matches the existing workflow model) |
| `ApprovalToken` | `token` (opaque signed string, **never logged**), `claims`: `case_id`, `rule_id`, `version`, `rule_hash`, `approver`, `role`, `target_engines[]`, `max_stage`, `issued_at`, `expires_at`, `nonce` |
| `Receipt` | `engine`, `artifact_id`, `rule_hash`, `published_at`, `status` |
| `RolloutPlan` | `stages[]` (`name`, `percent`, `min_dwell`, `check_interval`), `tolerances`, `breach_rules[]` |
| `MonitorResult` | `healthy`, `breaches[]`, `metrics{name: number}` |
| `AuditEvent` | `ts`, `actor`, `actor_role`, `case_id`, `action`, `object_ref`, `before_hash`, `after_hash`, `detail{}` |
| `PolicyHit` | `chunk_id`, `policy_clause_id`, `policy_hash`, `score`, `label` |

### 27.4 Error taxonomy (`errors.py`)

Used as Temporal `ApplicationError` types so retry policy is declarative.

| Type | Raised by | Retryable | Workflow handling |
| --- | --- | --- | --- |
| `SchemaFailure` | any stream validating a contract or rule | no | repair loop if inside an agent, else `NeedsHuman` |
| `GroundingFailure` | WS-3 | no | repair loop, then `NeedsHuman` |
| `PolicyViolation` | WS-3, WS-4 | no | fail the step and audit |
| `PolicyUnavailable` | gateway (WS-3) | later | pause the case and retry later; never relax policy |
| `TransientProviderError` | gateway, adapters | yes (backoff) | Temporal retry |
| `EvaluatorMismatch` | WS-2 | no | stop case, alert (indicates a compiler bug) |
| `Unbacktestable` | WS-2 | no | flag in pack; human decision |
| `EngineUnsupported` | WS-2 adapters | no | report; rule cannot ship to that engine |
| `ApprovalInvalid` | WS-4 verifier, WS-2 | no | reject deployment; alert |
| `NotFound`, `Conflict` | WS-1 registry | no | surface to caller |

### 27.5 Activity catalogue (frozen names; workflow code owned by WS-1)

| Activity | Queue | Owner | Input | Output | Idempotency key |
| --- | --- | --- | --- | --- | --- |
| `ingest_circular` | agents-light | WS-3 | `case_id`, `source` (url or upload ref) | `CircularRef` (`circular_id`, `content_hash`, `clause_count`) | `content_hash` |
| `check_applicability` | agents-gpu | WS-3 | `case_id`, `circular_id` | `Applicability` | circular hash + profile hash |
| `extract_obligations` | agents-gpu | WS-3 | `case_id`, `circular_id` | `ObligationSetRef` | circular hash + prompt version |
| `map_policies` | agents-gpu | WS-3 | `case_id`, `obligation_ids[]` | `mapping_ids[]` | obligation ids + policy index version |
| `author_rule` | agents-gpu | WS-3 | `case_id`, `mapping_ids[]` | `RuleRef` (draft stored via registry) | mapping ids + prompt version |
| `validate_rule` | agents-light | WS-2 | `RuleRef` | `ValidationReport` | rule hash |
| `run_backtest` | backtest | WS-2 | `RuleRef`, `snapshot_id` | `impact_id`, `result_hash` | rule hash + snapshot hash |
| `build_evidence_pack` | agents-light | WS-4 | `case_id`, `RuleRef`, `impact_id` | `pack_id`, `risk_tier` | rule hash + impact id |
| `evaluate_gates` | agents-light | WS-4 | `case_id`, `pack_id` | `GateResult` | pack id |
| `issue_approval_token` | agents-light | WS-4 | `case_id`, `Decision` | `ApprovalToken` (stored, not logged) | case + decision |
| `record_audit` | any | WS-1 | `AuditEvent` | ack | event hash |
| `publish_rule` | deploy | WS-2 | `ApprovalToken`, `RuleRef`, `engine` | `Receipt` | rule hash + engine |
| `activate_rule` | deploy | WS-2 | `Receipt`, `mode` (shadow, canary, live), `scope` | none | receipt + mode + scope |
| `deactivate_rule` | deploy | WS-2 | `Receipt` | none | receipt |
| `monitor_check` | monitor **\[P new queue\]** | WS-2 | `rollout_id`, `stage` | `MonitorResult` | rollout + stage + tick |

Worker module lists live in `deploy/workers.yaml` (owned by WS-1); each stream exposes an `ACTIVITIES` list in its own package, so adding an activity never edits another stream's file.

### 27.6 The nine ICDs

**ICD-1 Registry and persistence** (provider WS-1; consumers all). Python `Protocol` `Registry`, with an in-memory fake first and the Postgres implementation next.

| Method | Used by |
| --- | --- |
| `put_circular`, `get_circular`, `get_clause` | WS-3 |
| `put_obligations(case_id, items)`, `get_obligations(ids)` | WS-3, WS-4 |
| `put_mapping`, `get_mappings` | WS-3, WS-4 |
| `put_rule_version(rule, case_id, author) -> RuleRef` (immutable), `get_rule_version(ref)` | WS-2, WS-3, WS-4 |
| `put_impact_report`, `get_impact_report` | WS-2, WS-4 |
| `put_approval_pack`, `record_approval`, `record_deployment` | WS-4, WS-2 |
| `label_of(artifact_id)`, `set_label` | WS-3 (gateway), all writers |
| `lineage(rule_ref) -> Lineage` | WS-4 |

Separately, `PolicyIndex.search(query, k, label_max) -> list[PolicyHit]` is **provided by WS-3** over tables created by WS-1, and `SnapshotStore` by WS-2.

**ICD-2 Agent activities** (provider WS-3; consumer WS-1): the first five rows of 27.5 plus `ingest_circular`. Contract suite checks input and output schemas, determinism of the fake, error types raised, and that outputs reference only artefacts that exist in the registry.

**ICD-3 Rule and backtest service** (provider WS-2; consumers WS-1, WS-3, WS-4):

```text
RuleService.validate(rule: dict) -> ValidationReport          # exists today as validate_rule + lint
RuleService.diff(a: RuleRef, b: RuleRef) -> RuleDiff
RuleService.backtest(ref: RuleRef, snapshot_id: str) -> ImpactReport
SnapshotStore.list() / .meta(snapshot_id)  # id, hash, record count, masking level, fields available
```

**ICD-4 Engine adapter and deployment** (provider WS-2; consumer WS-1): the `EngineAdapter` protocol of section 6.8 plus the deploy-queue activities of 27.5. The deployment service imports `TokenVerifier` (ICD-5) and refuses any call without a valid token for the exact rule hash.

**ICD-5 Governance** (provider WS-4; consumers WS-1, WS-2):

```text
GatePolicy.evaluate(GateInput) -> GateResult                   # OPA-backed
EvidencePackBuilder.build(case_id, rule: RuleRef, impact_id) -> ApprovalPack
ApprovalService.issue(case_id, Decision, actor) -> ApprovalToken
TokenVerifier.verify(token, expected_rule_hash, engine, now) -> None   # raises ApprovalInvalid
```

`TokenVerifier` ships as a small, dependency-light library with the public key supplied by configuration.

**ICD-6 Model gateway** (provider WS-3; consumers WS-3 agents only): the HTTP API of section 9, plus `GatewayClient.chat(task, input_artifacts, messages, exclude_families=()) -> ChatResult(content, model_used, data_class)`. Gateway errors map to the 27.4 taxonomy (`policy_unavailable` becomes `PolicyUnavailable`, and so on). **No other stream calls a model directly.**

**ICD-7 Workflow and API** (provider WS-1; consumers WS-4 console and edge, WS-2 for emergency controls): OpenAPI file `openapi/api.v1.yaml` (endpoints of section 13.1) and the Temporal surface: workflows `CaseWorkflow`, `RolloutWorkflow`; update `decide`; signals `resolve_clarification`, `halt`, `resume`, `rollback`; queries `status`, `lineage`. A **mock server generated from the OpenAPI file** is published first so the console is never blocked.

**ICD-8 Audit and events** (provider WS-1 library; callers all): `audit.append(AuditEvent)`. Required `action` values and who emits them: `case.received`, `obligations.extracted`, `mapping.created`, `rule.drafted` (WS-3); `rule.validated`, `backtest.completed`, `deploy.published`, `deploy.activated`, `deploy.halted`, `deploy.rolled_back` (WS-2); `pack.built`, `gate.evaluated`, `approval.decided`, `token.issued`, `auth.denied`, `policy.denied` (WS-4); `model.call` (WS-3 gateway); workflow stage transitions (WS-1). `detail` never holds document text, prompts or secrets.

**ICD-9 Observability conventions** (provider WS-4; callers all): metric names `reg_<component>_<what>_<unit>`; allowed labels `component, task, outcome, data_class, engine, stage`; **forbidden labels** `case_id`, `rule_id`, user ids (cardinality); case and rule ids go on trace span attributes. Every service exposes `/healthz`, `/readyz`, `/metrics`; logs are JSON with `ts, level, component, trace_id, case_id, msg`.

### 27.7 Contract-test rule

Each ICD has `contract_tests/test_icdN.py` parametrised over `[fake, real]`. The **provider** keeps both variants green; **consumers** run the `fake` variant in their own CI; the `real` variant also runs in the integration pipeline. A fake is replaced by its real implementation only when the `real` variant passes.

