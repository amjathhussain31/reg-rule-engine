"""Deployment-zone worker process (invariant 1): the ONLY code that reaches rule engines.

    python -m services.deployment.serve

Holds the PUBLIC approval key (file `APPROVAL_PUBLIC_KEY_FILE`), never the private one; redeems token references from
Postgres and consumes nonces there (single use across every deploy worker). Serves only the `deploy` task queue.
Engines: the sandbox adapter (release 1). Environment: DATABASE_URL, TEMPORAL_ADDRESS, APPROVAL_PUBLIC_KEY_FILE.
"""
from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from temporalio.client import Client

from services.approval.pg_store import PostgresNonces, PostgresTokenVault
from services.approval.tokens import TokenVerifier
from services.deployment import worker as deploy_worker
from services.deployment.engine import SandboxAdapter
from services.deployment.service import DeploymentService
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry


def build_service(env=os.environ) -> DeploymentService:
    url = env["DATABASE_URL"]
    pub = serialization.load_pem_public_key(Path(env["APPROVAL_PUBLIC_KEY_FILE"]).read_bytes())
    return DeploymentService(PostgresRegistry(url), PostgresAuditLog(url), PostgresTokenVault(url),
                             TokenVerifier(pub, nonces=PostgresNonces(url)), {"sandbox": SandboxAdapter()})


async def main() -> None:
    deploy_worker.configure(build_service())
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        await deploy_worker.build_worker(client, ex).run()


if __name__ == "__main__":
    asyncio.run(main())
