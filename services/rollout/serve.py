"""Governance and monitor worker processes (separate from the deployment zone and from the agents).

    ROLLOUT_ROLE=governance|monitor python -m services.rollout.serve

governance  `evaluate_gates`, `record_rollout_audit`: asks OPA (fails closed) and reads the approvers and acknowledged
            flags the API recorded in Postgres. Holds no key and reaches no engine.
monitor     `monitor_check`: reads what the engine reported (`engine_observation`) and compares alert rates with the
            plan's tolerance. A silent engine counts as unhealthy (no traffic = no evidence).
Environment: DATABASE_URL, TEMPORAL_ADDRESS, OPA_URL.
"""
from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from services.approval.pg_store import PostgresApprovalState, PostgresObservations
from services.governance.gates import OpaGates
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry

from . import activities as act


def build_context(env=os.environ) -> act.RolloutContext:
    url = env["DATABASE_URL"]
    state, obs = PostgresApprovalState(url), PostgresObservations(url)

    def observe(rule_hash: str, stage: str) -> act.Observation:
        alerts, records = obs.totals(rule_hash, stage)
        return act.Observation(alerts=alerts, records=records)

    return act.RolloutContext(registry=PostgresRegistry(url), audit=PostgresAuditLog(url),
                              gates=OpaGates(url=env["OPA_URL"]), approvers_of=state.approvers,
                              acknowledged_of=state.acknowledged, observe=observe)


ROLES = {
    "governance": (act.TQ_GOVERNANCE, act.GOVERNANCE_ACTIVITIES),
    "monitor": (act.TQ_MONITOR, act.MONITOR_ACTIVITIES),
}


async def main() -> None:
    role = os.environ["ROLLOUT_ROLE"]
    queue, activities = ROLES[role]
    act.configure(build_context())
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        await Worker(client, task_queue=queue, activities=activities, activity_executor=ex).run()


if __name__ == "__main__":
    asyncio.run(main())
