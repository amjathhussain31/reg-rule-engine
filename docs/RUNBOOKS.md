# Runbooks (P9.3)

One section per alert in `deploy/compose/prometheus/alerts.yml` (each alert's `runbook` annotation is an anchor here;
`tests/unit/test_runbooks.py` checks they match). Status: written, NOT exercised on a live stack (no Docker here).
Every action below goes through the API or the console; nobody edits the registry or the deployment pointers by hand.

## rollout-halted
A rollout stopped (monitor breach, gate denial or a human halt) and was rolled back. Invariant 7: it does not resume by itself.
1. Console -> case -> Rollout: read the state, stage and breaches.
2. Check `/audit?case_id=...` for `deploy.halted` and `deploy.rolled_back`; `rollback_unverified` means the pointer was NOT confirmed back: treat as an incident, verify the engine's live version directly.
3. Decide: Resume (restarts from shadow) only after the cause is understood, or Abandon. Both need an approver.

## rollback-unverified
The controller could not confirm the previous version is live after 3 attempts.
1. Stop further rollouts for the rule. 2. Ask the deployment owner to read the engine's active version for the rule. 3. If wrong, flip the pointer to the previous immutable version through the deployment service (never delete artefacts). 4. Record the outcome on the case.

## audit-chain-broken
`GET /audit` reports `verified: false`. Treat as a security incident.
1. Freeze deployments (stop the deploy worker). 2. Compare `head()` with the copy stored outside the database (P9.4). 3. Escalate to security; do not repair rows.

## gateway-denials-spike
Many `denied` or `budget_exceeded` outcomes at the model gateway.
1. Read `/v1/metrics` (token required): outcome counts by task and data class. 2. `denied` for restricted/unlabelled input is correct behaviour: find the caller that sends it. 3. `budget_exceeded`: a loop in an agent; check the case, raise the per-case budget only with the owner's approval.

## provider-outage
Circuit breaker open for the cloud provider (`/v1/health/models`).
Failover stays inside the allowed data classes (spec 16.3 #7). If no eligible model remains the gateway answers `policy_unavailable`: cases pause, nothing is relaxed. Wait or switch the gateway mode with the owner; never raise a model's allowed class to get unblocked.

## approval-queue-stale
Cases sit in `PendingApproval` beyond the SLA. Check approver roster and MFA (`amr`); a requester or author cannot decide their own case, so a second person is needed. Tokens expire after 24 h: an expired approval needs a new decision.

## backtest-guardrail-flag
A pack carries a guardrail flag (for example volume more than 3x the baseline). The impact gate blocks approval; the author revises the rule, a human does not override it by hand.

# Production steps (not needed on a laptop)

These are steps for a real deployment. The local stack (`docs/RUN_LOCAL.md`) runs without them. Status: written, NOT
exercised (no Temporal cluster, no Docker in the web VM that built this).

### Temporal: mTLS and an authorizer (P9.2 finding H1, remainder)
The local Temporal dev server listens on `localhost:7233` with no TLS and no authorization: anyone who can reach the
port can start workflows, send signals (`halt`, `resume`) and poll task queues. In production:
1. **mTLS between everything and the frontend.** Issue a server certificate for the Temporal frontend and one client
   certificate per component (API, case worker, deployment worker, governance worker). Configure the cluster's
   frontend TLS with `requireClientAuth: true` and the CA that signed the client certificates. Components connect with
   `temporalio.client.Client.connect(address, namespace=..., tls=TLSConfig(server_root_ca_cert=..., client_cert=...,
   client_private_key=...))`; keep the keys in a secret store, never in the image or the repository.
2. **Authorizer.** Set the server's `authorizer` and a `claimMapper` that reads a JWT (Keycloak can issue it) so each
   caller gets `reader`, `writer` or `admin` on the namespace only as its role allows: the API gets `writer` (start,
   query, update, signal); workers get `worker`-level access; nobody but operators gets `admin`.
3. **The `deploy` queue is not separately protected by Temporal.** Temporal authorizes per namespace, not per task
   queue, so any caller allowed to poll in the namespace could poll `deploy`. What keeps invariant 1 true is the second
   lock: the `deploy` activities receive only a receipt and a `token:<uuid>` reference, and only the deployment zone
   can redeem that reference (the vault) and holds the engine adapters and the token verifier. Run the vault as a
   service reachable ONLY from the deployment zone's network segment, and give the signing key only to the governance
   service.
4. **Human signals.** `resume` after a halt must come from a human. Route it through the API (approver role, audited);
   do not give operators' shells signal rights in the same namespace. A signed `resume` that the workflow verifies is
   still open work (listed in `docs/PROGRESS.md`).

### Splitting the workers (what the one-process demo hides)
`tools/demo_local.py` runs the API, the case workflow, the governance and monitor workers and the deployment worker in
ONE Python process so that they share three in-memory objects: the token vault, the used-token set and the set of
distinct approvers per rule hash. Before splitting them across machines, replace each with a shared store:
- token vault -> a service or table that only the governance service writes and only the deployment zone reads;
- used-token (nonce) set -> a table with a unique key on the nonce, written by the deployment zone;
- approvers per rule hash -> read from the approval records in the registry instead of memory.
Until then do not run more than one deployment worker, and do not run the governance activities away from the API.

## exporter-down
**Meaning:** Prometheus cannot scrape the gateway or the platform exporter, or the exporter cannot read Postgres. While
this is true the other alerts are blind (silence is not health).
**Do:** `docker compose --profile app ps exporter gateway`; `docker compose logs exporter | tail`; check Postgres is
healthy. Restart the exporter (`docker compose --profile app up -d exporter`). Do not clear other alerts until it is back.
