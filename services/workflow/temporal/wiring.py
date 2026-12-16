"""Build a worker's case components from the environment (P6.1). No secret is read here except through the
gateway client (service tokens). Provider keys never reach this process: agents call the gateway (ICD-6).

    DATABASE_URL         registry + audit log (Postgres; connect as a member of regengine_runtime)
    DOCUMENT_ROOT        folder of submitted circulars (read-only)
    GATEWAY_URL          model gateway, with AGENT_TOKEN and CRITIC_TOKEN (service tokens)
    SNAPSHOT_ROOT, SNAPSHOT_ID   backtest snapshots (created and pinned by the snapshot registrar)
    BANK_PROFILE_JSON    {"id": ..., "licence": ..., "products": [...], "roles": [...]}
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from services.agents.applicability import BankProfile
from services.gateway.client import HttpGatewayClient
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry
from services.retrieval.hybrid import PgIndex
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore


def steps_from_env(env=os.environ) -> CaseSteps:
    url = env["DATABASE_URL"]
    registry = PostgresRegistry(url)
    store = ParquetSnapshotStore(Path(env["SNAPSHOT_ROOT"]))
    gw = env["GATEWAY_URL"]
    return CaseSteps(CaseDeps(
        registry=registry, audit=PostgresAuditLog(url), documents=DocumentStore(Path(env["DOCUMENT_ROOT"])),
        author=HttpGatewayClient(gw, env["AGENT_TOKEN"], "unscoped"),
        critic=HttpGatewayClient(gw, env["CRITIC_TOKEN"], "unscoped"),
        profile=BankProfile(**json.loads(env["BANK_PROFILE_JSON"])),
        backtester=Backtester(store, registry=registry), snapshot_id=env["SNAPSHOT_ID"],
        index=PgIndex(registry._pool)))
