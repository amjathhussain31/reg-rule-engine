# ADR 0005: Approval state in Postgres; the signing key lives in one process, the deployment zone gets the public key

- Status: Accepted (2026-12-15, owner decision)
- Builds on: invariants 1, 4 and 6; P6.4 (tokens), P9.2 findings S2 and "persistent vault / nonce set / approver set"

## Decision
- **Not merged.** The approval service and the deployment zone stay separate processes with separate rights.
- **Approval state is in Postgres** (migration 0009, append-only like the rest): `approval_token` (the signed token by
  reference), `token_nonce` (single use: the INSERT is the atomic consume), `approver_record`, `guardrail_ack`,
  `engine_observation`. Nothing that decides an approval lives only in a process's memory any more.
- **The Ed25519 private key is a file mounted only into the process that issues tokens** (`api`, which hosts the
  `ApprovalService`). The deployment worker gets the PUBLIC key file only; it can verify, never sign. The agent workers,
  gateway, governance and monitor workers get neither.
- Tokens still never travel through Temporal or the API: callers get `token:<uuid>`; only the deployment zone redeems it.

## Consequences
- Several deploy workers can run: a token is consumed once across all of them.
- The governance worker sees the approvers the API recorded (it reads `approver_record`).
- One login role still reads and writes every table (the `regengine_runtime` split per service is an open P9.2 item):
  a compromised worker could in theory read `approval_token`, but a token alone is useless without a matching rule
  hash, an unexpired TTL and an unconsumed nonce, and the key never leaves the API's file.
- Key rotation = replace the two files and restart; tokens signed with the old key stop verifying (24 h TTL anyway).
- Local runs: `tools/run_bootstrap.py` generates the key pair under `.run/secrets/` (git- and docker-ignored). Production
  would use a secret manager or HSM instead of a file.
