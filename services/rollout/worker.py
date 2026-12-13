"""Workers that make `RolloutWorkflow` runnable under Temporal (P9.2 finding S2).

    deploy        publish_rule, activate_rule, deactivate_rule   (deployment zone: the only code that reaches engines)
    governance    evaluate_gates, record_rollout_audit
    monitor       monitor_check

`build_rollout_workers` builds one Worker per queue so each queue keeps its own process boundary when you split them;
`tools/demo_local.py` runs all of them in ONE process for a laptop (it holds the in-memory token vault and approver
set, see docs/RUNBOOKS.md "Splitting the workers"). The workflows themselves are served by the orchestration worker
(`services.workflow.temporal.worker`). NOT RUN in the web VM: needs a Temporal server.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from temporalio.worker import Worker

from services.deployment import worker as deploy_worker

from . import activities as act
from .workflow import RollbackWorkflow, RolloutWorkflow

TQ_ORCHESTRATION = "case-orchestration"


def build_rollout_workers(client, ctx: act.RolloutContext, deploy_service, executor: ThreadPoolExecutor,
                          *, with_workflows: bool = True) -> list[Worker]:
    deploy_worker.configure(deploy_service)
    act.configure(ctx)
    ws = [
        Worker(client, task_queue=deploy_worker.TQ_DEPLOY, activities=deploy_worker.ACTIVITIES,
               activity_executor=executor),
        Worker(client, task_queue=act.TQ_GOVERNANCE, activities=act.GOVERNANCE_ACTIVITIES,
               activity_executor=executor),
        Worker(client, task_queue=act.TQ_MONITOR, activities=act.MONITOR_ACTIVITIES, activity_executor=executor),
    ]
    if with_workflows:
        ws.append(Worker(client, task_queue=TQ_ORCHESTRATION, workflows=[RolloutWorkflow, RollbackWorkflow]))
    return ws
