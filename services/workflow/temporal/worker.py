"""Workers. One process per role so GPU, backtest and orchestration capacity scale independently.
Activity workers call `wiring.steps_from_env()` to build their components.
The `deploy` task queue is intentionally NOT served here: only deployment-zone workers (WP10) poll it.

    WORKER_ROLE=orchestration|agents-light|agents-gpu|backtest python -m services.workflow.temporal.worker
"""
from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from services.rollout.workflow import RollbackWorkflow, RolloutWorkflow  # noqa: E402,I001

from . import real_activities as act
from .models import TQ_AGENTS_GPU, TQ_AGENTS_LIGHT, TQ_BACKTEST, TQ_ORCHESTRATION
from .workflows import CaseWorkflow

ROLES = {
    "orchestration": (TQ_ORCHESTRATION, [CaseWorkflow, RolloutWorkflow, RollbackWorkflow], []),
    "agents-light": (TQ_AGENTS_LIGHT, [], act.LIGHT_ACTIVITIES),
    "agents-gpu": (TQ_AGENTS_GPU, [], act.AGENT_ACTIVITIES),
    "backtest": (TQ_BACKTEST, [], act.BACKTEST_ACTIVITIES),
}


def build_worker(client: Client, role: str, executor: ThreadPoolExecutor) -> Worker:
    queue, workflows, activities = ROLES[role]
    return Worker(client, task_queue=queue, workflows=workflows, activities=activities,
                  activity_executor=executor, max_concurrent_activities=8)


async def main() -> None:
    role = os.environ["WORKER_ROLE"]
    if role != "orchestration":
        from .wiring import steps_from_env

        act.configure(steps_from_env())
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        await build_worker(client, role, ex).run()


if __name__ == "__main__":
    asyncio.run(main())
