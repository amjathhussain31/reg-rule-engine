# Learning log

One entry per task, written by Claude BEFORE the build (why, alternatives, plan) and finished AFTER it (what happened,
2 teach-back questions with answers). Plain words. Newest first. The owner reads this after the fact; if something
does not make sense, say so and it gets rewritten.

Entry format:

    ## <task id> <title> (<date>)
    **What and why.** ...
    **Alternatives.** ...
    **Plan.** files, interfaces, tests that prove it
    **What happened.** (after the build)
    **Teach-back.**
    1. Question? Answer.
    2. Question? Answer.

---

## P1.3 (part 2) Snapshot pin in the registry (2026-12-10)
**What and why.** A backtest snapshot is a folder of files with its own `meta.json` that says "synthetic or real" and
which label it has. Someone who can write to that folder could edit the file, recompute its checksum, and turn real
bank data into "synthetic, PUBLIC". The owner decided (no HMAC) that the *registry* remembers, per snapshot id, its
content hash, label and synthetic flag, and the backtester refuses a snapshot whose own file disagrees. This protects
the rule that real data stays RESTRICTED and never reaches a model, and invariant 5 (a result is tied to exact data).
**Alternatives.** (a) Sign `meta.json` with a secret key (HMAC): one more secret to guard and rotate, and the owner
ruled it out. (b) Trust the file and rely on folder permissions: not enough, the point is that the file can be edited.
(c) A row in Postgres that can never change (chosen): no new secret, the same append-only triggers as the rest.
**Plan.** New `SnapshotPin` model; `put_snapshot_pin` / `get_snapshot_pin` on the Registry protocol, the fake and
Postgres (table `snapshot_pin`, migration 0004, append-only, real data must be RESTRICTED); the backtester compares the
pin with the metadata it just verified. Without a registry it refuses to run (only a test can opt in, and then only synthetic data runs). Also: every field of `meta.json`
is type-checked and any malformed file is a `SchemaFailure`.
**What happened.** Built with tests (`tests/unit/test_snapshot_pin.py`, the pin cases of the shared registry suite) and
mutations. A forged file (flag flipped, checksum recomputed) is refused by the pin. Two protections turned out to cover
each other (the type check and the strict `is True` guard on `synthetic`), so removing either alone is invisible to a
test; the combined behaviour is tested.
**Teach-back.**
1. Why does the backtester refuse unpinned snapshots instead of allowing them when `synthetic` is true? Because the
   `synthetic` claim comes from the same file a forger controls; only a record kept outside that file can vouch for it.
2. Why is the pin itself append-only? If a pin could be rewritten, a forger who reaches the database could simply
   rewrite the pin to match the forged file; append-only plus the table-owner privilege separation (still to do,
   P1.2 item 2) is what makes the pin worth trusting.

## P1.3 Postgres Registry, core (2026-12-10)
**What and why.** The `Registry` is the place where every artefact of a case is stored: circulars, clauses,
obligations, mappings, rule versions, backtest results, approval packs, approvals and deployments. Until now only an
in-memory fake existed. The real one stores them in PostgreSQL, so that lineage ("which clause led to this rule, who
approved it, where was it deployed") survives restarts and can be queried (invariant 3), rule versions can never be
edited after the fact (invariant 6), and a backtest result stays tied to the exact rule and data it was run on
(invariant 5).
**Alternatives.** (a) Keep only the fake: no durability, so no real lineage. (b) An ORM (SQLAlchemy models): more code
and magic, and the schema is already written as plain SQL migrations that the P1.2 review hardened. (c) Plain
`psycopg` with explicit SQL, one transaction per call (chosen): every constraint and trigger of P1.2 stays visible and
testable. One suite, `Icd1Suite`, runs against both the fake and the real registry, so they cannot drift apart.
**Plan.** `services/registry/postgres.py` implements the protocol. Every call is one transaction under READ COMMITTED
(a trigger insists on it). Numbers inside jsonb are read back as `Decimal`, never float. A stored rule is re-hashed on
every read, so content edited behind the registry's back is refused. Labels are a graph walked by a recursive query.
Database errors are translated into the contract's error types without echoing the data.
**What happened.** Built, and two reviews (security, guardian) found real problems that were fixed: the database
password could be logged by the connection pool, a read could show a lower label than the data deserves, and several
"already stored" cases silently kept old facts. Each fix has a test that runs on both the fake and Postgres.
**Teach-back.**
1. Why is a stored rule re-hashed every time it is read? Because the table owner can edit rows with the triggers
   switched off; the hash is what the approval was bound to (invariant 4 and 6), so content that no longer matches its
   hash must be refused, not served.
2. Why does an obligation read show the label of its circular and not only its own? The obligation carries the
   circular's verbatim text; if the circular is RESTRICTED, the text is too. Anything that sends it to a model must see
   RESTRICTED (the rule "restricted data never reaches any model").

## P1.4 Registry-backed label store for the gateway (2026-12-10)
**What and why.** The model gateway decides which models may see a prompt from the classification labels of the
artefacts the prompt is built from (rule: restricted data never reaches any model). Until now those labels lived in a
dict seeded from an environment variable. The real labels live in the Registry and follow a derived-from graph
(a clause is at least as secret as its circular), so the gateway now asks the Registry on every call.
**Alternatives.** (a) Copy labels into the gateway and sync them: a stale copy could show a lower label after a raise,
which leaks. (b) A cache with a TTL: same risk, so none for now. (c) Ask the Registry each time (chosen); a cache can
come later only with invalidation on label raises.
**Plan.** `services/gateway/label_store.py` (`RegistryLabelStore`): unknown artefact -> no label -> 403 (as before);
any other failure (database down, timeout) -> `LabelStoreUnavailable` -> 503, never a default label and never the
cause in the answer. `serve.py` uses it when `DATABASE_URL` is set. Tests: a stand-in registry (unit), real Postgres
(label derived from the circular, a later raise takes effect on the next call, a closed pool fails closed).
**What happened.** Built; the tests found that artefact ids carry a type prefix (`circular:<id>`), which my first
test had missed. No guarded file changed (`policy.py`, `config.py`, `labels.py` untouched).
**Teach-back.**
1. Why 503 and not 403 when the database is down? 403 says "this artefact is unlabelled", a statement about the data;
   503 says "I cannot tell", so callers retry instead of treating the artefact as broken. Both deny the call.
2. Why no cache yet? A cached label could lag behind a raise, and a lower label than the truth is the one error that
   leaks data.

## P1.5 Hash-chained audit log + verifier (2026-12-10)
**What and why.** Lineage (invariant 3) is only worth something if the record of who did what cannot be changed
quietly. Each audit event now stores the hash of the event before it, and its own hash covers that link plus all its
fields. Change, remove, insert or reorder one event and every later hash stops matching; `verify` names the first
bad event.
**Alternatives.** (a) Rely on the append-only triggers only: the table owner can switch them off. (b) A signed log
(HMAC/Ed25519): needs key management, so it waits for the P6.4 decision. (c) Chain (chosen) plus a database trigger
that keeps the chain one line (no fork) plus an externally anchored head (later).
**Plan.** `services/registry/audit_chain.py` (pure hash and verify), `audit_pg.py` (`PostgresAuditLog`, one writer at
a time under an advisory lock), migration 0005 trigger, the in-memory fake chained with the same code. Tests: edit,
delete, reorder, forged insert, relink-after-delete, concurrency, owner tampering with triggers off, and
`tools/mutation_check_audit.py` (11/11 caught; the first run found that `prev` missing from the hash survived, which
led to the relink test).
**Honest limit.** Someone who can rewrite the whole table can recompute the whole chain, and dropping the newest
events is invisible without a head hash stored elsewhere. `head()` and `verify(expected_head=...)` exist for that;
storing the head outside the database is open (P7/P9).
**Teach-back.**
1. Why must `prev` be inside the hash and not only in a column? Otherwise deleting event 2 and pointing event 3 at
   event 1 leaves every hash valid.
2. Why does the chain not protect against a full rewrite? Hashes are public computations; only a copy of the newest
   hash kept out of the writer's reach exposes a rewritten history.

## P3.2 Gateway resilience: retry, circuit breaker, partitioned cache (2026-12-10)
**What and why.** Model providers fail and slow down. The gateway must keep working without ever loosening the rule
"only approved models for this data class" (invariants: restricted data never reaches a model; failover never crosses
a data class). So everything new only decides HOW to walk the list the policy already approved.
**Alternatives.** (a) Retry inside the adapters: hides failures from the breaker. (b) One global breaker: one bad model
would shut the others. (c) A cache keyed only by prompt: it could answer an INTERNAL request with an answer stored
for PUBLIC. Chosen: breaker per model, bounded full-jitter retry on the same model, cache keyed by data class AND model.
**Plan.** `services/gateway/resilience.py` + wiring in `app.py` (not a guarded file; `policy.py`/`config.py` untouched,
so new settings are constructor arguments, env vars in `serve.py`). Defaults of `create_app` keep the old behaviour
(no retry, no cache); `serve.py` turns retries (2) and cache on. Tests: 18 in `test_gateway_resilience.py`;
`tools/mutation_check_gateway_resilience.py` 13/13 caught (two first-run survivors showed the cache-partition test was
too weak: the leak only exists for a model allowed in two classes, so I added exactly that test).
**Not done.** Active health probes (today: passive, from the breaker, at `/v1/health/models`); the token budget is still in memory.
**Teach-back.**
1. Why is the cache hit checked after the policy check and keyed by model? Policy decides who may answer; the cache
   only skips a call. If the key lacked the model, text from model A could be served as if model B had written it.
2. Why does a non-retryable error not trip the breaker? It means OUR request was bad, not that the model is unhealthy.

## P3.3 `GatewayClient` for agents (2026-12-10)
**What and why.** Agents (extractor, mapper, critic) must reach models only through the gateway (invariant 1: no agent
code holds provider or deployment credentials). `HttpGatewayClient` is the one thing they import: it sends the agent's
own service token, the case id, the task and the NAMES of the input artefacts, and returns text, model used and data
class. It never chooses a model; the gateway's policy does.
**Error mapping (27.4).** Policy denials (restricted data, unlabelled input, wrong task, bad token, budget) ->
`PolicyViolation` (never retried); no eligible model or label store down -> `PolicyUnavailable` (retry later, policy is
never relaxed); every provider failed, transport error, 5xx, malformed answer -> `TransientProviderError` (Temporal
retries with backoff); bad request -> `SchemaFailure`. An unknown gateway code is mapped by HTTP status and never
treated as success. Transport errors do not echo host names.
**Plan and result.** `services/gateway/client.py`, 17 tests in `tests/integration/test_gateway_client.py`, run against
the real gateway app in-process and against canned answers. Empty artefact lists and empty messages are refused
client-side without a network call.
**Teach-back.**
1. Why is a 403 not retried but a 502 is? A 403 is a decision about the data; asking again gives the same answer. A
   502 means providers were down; later they may be up.
2. Why must the client send artefact names instead of a data class? The agent could claim "public" for restricted
   text; the gateway computes the class itself from the registry's labels.

## P3.6 Parity harness skeleton (2026-12-10)
**What and why.** ADR 0001 makes models replaceable, so we need a repeatable way to say "family B answers this task set as
well as family A" before switching (spec 9). The harness runs the same cases against each model family through the
`GatewayClient` (so policy and audit still apply) and writes a report.
**Alternatives.** Calling providers directly would bypass the gateway's policy and audit; rejected. A pinned-model header
would need a gateway change; instead `exclude_families` already exists, so "all families but F" aims at F.
**Plan and result.** `services/evaluation/parity.py`: `ParityCase` (task, input artefacts, messages, a pure check),
`run_parity`, `ParityReport` (summary, disagreements, JSON, Markdown, hash without latency). Reports hold ids, verdicts,
error class names and output hashes, never prompt or answer text. A case over RESTRICTED data shows `PolicyViolation` for
every family: that is the right "result", not a harness error. Real model calls come with P3.4.
**Teach-back.**
1. Why does the report hash exclude latency? So two runs that behave the same compare equal; latency is noise.
2. Why record an error as a verdict instead of raising? One unavailable model must not hide how the other did, and the
   error class (policy vs transient) is itself a finding.

## P3.1 and P3.4 Groq as provider, first live calls (2026-12-10)
**What and why.** The owner chose Groq. The gateway now has a real provider: `policies/models/routes.yaml` points at
Groq's OpenAI-compatible endpoint with two tiers from two families (gpt-oss-120b strong, qwen3.8-27b fast), and a live
test sends a trivial PUBLIC prompt to each tier through the gateway.
**The careful part.** The config file used to say `private_endpoint: true` for the models. That flag means "the contract
guarantees zero retention, no training and an approved region". Nobody has checked that for this Groq account, so I set
it to false and allowed only `public` data. The result is deliberate: internal data gets `policy_unavailable` instead of
being sent out on an unverified promise. When the owner confirms the terms, two lines change.
**Alternatives.** (a) Keep `private_endpoint: true` as in the placeholder: faster, but asserts a fact we do not know.
(b) Same family for both tiers: simpler, but then the critic could not be a different family.
**Result.** `tests/integration/test_gateway_live_groq.py` (skipped without `LLM_API_KEY`): both tiers answer, the audit
holds hashes and token counts but no prompt text and not the key, the critic can be forced onto the other family,
internal and restricted data are refused without a provider call. Key checked by length only, never printed.
**Teach-back.**
1. Why is a model allowed for `public` only? Class rules decide what may leave the bank; with no confirmed contract the
   only data that may go out is data that is already public.
2. Why did the first live run fail with "Event loop is closed"? The adapter's async HTTP client belongs to one event
   loop, and the test client created a new loop per call; keeping the client open in a `with` block shares one loop.

## P1.3 (last part) Least-privilege runtime role (2026-12-10)
**What and why.** The database blocks UPDATE, DELETE and TRUNCATE on the lineage and audit tables with triggers. But the
table OWNER can switch triggers off (`ALTER TABLE ... DISABLE TRIGGER`), and so could the services, because they connected
as the owner. That made every read-time hash check the only real guard (invariants 3, 5, 6). Now the services can connect
as `regengine_runtime`, a role that owns nothing and may only SELECT and INSERT (plus raising labels and the
`business_unit` column).
**Alternatives.** (a) Row-level security: protects rows, not the triggers. (b) Revoke from the owner: owners cannot be
stopped; the fix is not to use the owner at run time. (c) Create the role inside the migration: needs superuser-level
rights and would hide a deployment step; chosen instead: provisioning creates the role (like the `vector` extension),
migration 0006 only grants to it.
**Plan and result.** `migrations/versions/0006_runtime_privileges.py`; `role=` option on `PostgresRegistry` and
`PostgresAuditLog` (`SET ROLE` for the session). Proof: the WHOLE ICD-1 contract suite now also runs as the runtime role
(243 tests pass), 28 privilege tests (cannot update, delete, truncate, disable or drop triggers, replace the trigger
function, create objects, set `session_replication_role`, reset sequences, read `alembic_version`; a GRANT by it does
nothing; every table must be readable and insertable and nothing beyond), the audit chain verifies as that role, and
`tools/mutation_check_privileges.py` caught 11 of 11 weakenings.
**Limits.** CI and this VM connect as a superuser and then `SET ROLE`; a real deployment must connect the services with a
LOGIN user that is a member of `regengine_runtime` and has no other rights. If the role does not exist when the
migration runs, nothing is granted (NOTICE only): provisioning must create it first. A new table needs an explicit grant
in its migration; a test fails otherwise.
**Teach-back.**
1. Why not simply make the triggers stronger? A trigger belongs to the table; its owner can disable it. Only taking the
   owner's rights away from the running service closes that door.
2. Why run the whole contract suite as the runtime role? A role that is too weak breaks the service, and a role that is
   too strong is caught by the privilege tests: the two together show "exactly enough".

## P4.2 Parser and clause tree with offsets (synthetic text only)

**What:** `services/ingestion/parse.py` turns plain text or HTML into a `Circular` with `Clause`s (id, path, page) plus
offsets into one normalised text. **Why:** invariant 2 (verbatim spans): grounding compares an obligation's span with
clause text, so the clause text must be an exact slice (`text[start:end] == clause.text`, tested) and nothing may be
rewritten after slicing. **Alternatives:** an HTML library (BeautifulSoup, a new dependency, so no; stdlib `html.parser`
is enough); NFKC normalisation (rejected: it changes characters). **Hidden text:** HTML elements a human cannot see
(`display:none`, `hidden`, `aria-hidden`, script/style) never become clauses; they are returned in `hidden_text` for P4.3
to flag, because hidden text is a prompt-injection route. PDF is P4.1 (needs your `/decision`).
**Tests:** `tests/unit/test_ingestion_parse.py` (8).

Teach-back 1: why must offsets refer to the normalised text, not the raw input? *Because grounding checks exact
substrings; a span measured in the raw text would not match after line-ending or Unicode normalisation.*
Teach-back 2: why is hidden HTML text returned rather than dropped? *So P4.3 can flag it; silent dropping would hide an
injection attempt from the reviewer.*
