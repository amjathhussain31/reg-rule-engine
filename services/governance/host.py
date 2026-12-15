"""The process that holds the approval signing key: `uvicorn services.governance.host:app` (ADR 0005).

It is the API (`services.api.serve.build`) plus the `ApprovalService`. The API package itself imports nothing from
`services.approval` (invariant 1, `test_invariant_1_...` scans it); this module is the one composition root that does.
Tokens, approvers and acknowledged flags are written to Postgres, so the deployment and governance workers see them.

    APPROVAL_SIGNING_KEY_FILE   the Ed25519 PRIVATE key (mounted into this container only)
    ROLLOUT_PLAN                `spec` (24 h shadow, long dwells) or `local` (30 s dwells); both use the 25 % tolerance
plus everything `services.api.serve` reads.
"""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from services.api.serve import build
from services.approval.pg_store import PostgresApprovalState, PostgresTokenVault
from services.approval.tokens import ApprovalService
from services.rollout.plans import plan_from_name


def build_host(env=os.environ):
    key = serialization.load_pem_private_key(Path(env["APPROVAL_SIGNING_KEY_FILE"]).read_bytes(), password=None)
    url = env["DATABASE_URL"]

    def approvals(registry):
        # The first approval covers shadow; canary and live tokens come from `issue_stage` after N distinct approvers.
        return ApprovalService(key, registry, PostgresTokenVault(url), engines=("sandbox",), max_stage="shadow",
                               state=PostgresApprovalState(url))

    return build(env, approvals=approvals, rollout_plan=plan_from_name(env.get("ROLLOUT_PLAN", "spec")))


app = build_host()
