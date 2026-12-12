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
