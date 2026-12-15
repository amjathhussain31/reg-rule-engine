"""Deployment-zone worker process (invariant 1): the ONLY code that reaches rule engines.

    python -m services.deployment.serve

Holds the PUBLIC approval key (file `APPROVAL_PUBLIC_KEY_FILE`), never the private one; redeems token references from
Postgres and consumes nonces there (single use across every deploy worker). Serves only the `deploy` task queue.
Engines: the sandbox adapter (release 1). Environment: DATABASE_URL, TEMPORAL_ADDRESS, APPROVAL_PUBLIC_KEY_FILE.
FEED_ENABLED=1 also runs the synthetic traffic feed (`feed.py`, sandbox engine only); FEED_MODE_FILE picks the scenario.
"""
from __future__ import annotations

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from temporalio.client import Client

from services.approval.pg_store import PostgresNonces, PostgresObservations, PostgresTokenVault
from services.approval.tokens import TokenVerifier
from services.deployment import worker as deploy_worker
from services.deployment.engine import SandboxAdapter
from services.deployment.feed import TrafficFeed, read_mode
from services.deployment.service import DeploymentService
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry


def build_service(env=os.environ) -> tuple[DeploymentService, SandboxAdapter]:
    url = env["DATABASE_URL"]
    pub = serialization.load_pem_public_key(Path(env["APPROVAL_PUBLIC_KEY_FILE"]).read_bytes())
    sandbox = SandboxAdapter()
    return DeploymentService(PostgresRegistry(url), PostgresAuditLog(url), PostgresTokenVault(url),
                             TokenVerifier(pub, nonces=PostgresNonces(url)), {"sandbox": sandbox}), sandbox


def start_feed(sandbox: SandboxAdapter, env=os.environ) -> threading.Event | None:
    if env.get("FEED_ENABLED") != "1":
        return None
    mode_file = Path(env.get("FEED_MODE_FILE", "/app/var/feed/mode"))
    mode_file.parent.mkdir(parents=True, exist_ok=True)
    feed = TrafficFeed(sandbox, PostgresObservations(env["DATABASE_URL"]).record, mode=lambda: read_mode(mode_file))
    stop = threading.Event()
    threading.Thread(target=feed.run, args=(stop, float(env.get("FEED_INTERVAL", "2"))), name="traffic-feed",
                     daemon=True).start()
    return stop


async def main() -> None:
    service, sandbox = build_service()
    deploy_worker.configure(service)
    start_feed(sandbox)
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        await deploy_worker.build_worker(client, ex).run()


if __name__ == "__main__":
    asyncio.run(main())
