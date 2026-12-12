"""Deployment-zone worker: serves ONLY the `deploy` task queue (invariant 1). It holds the token verifier (public key)
and the engine adapters; no agent worker can run these activities, and this worker runs no agent code.

    python -m services.deployment.worker      (needs a Temporal server; NOT RUN in the web VM)
"""
from __future__ import annotations

from temporalio import activity
from temporalio.exceptions import ApplicationError

from services.contracts import errors

TQ_DEPLOY = "deploy"
_SERVICE = None


def configure(service) -> None:
    global _SERVICE
    _SERVICE = service


@activity.defn(name="publish_rule")
def publish_rule(case_id: str, ref: dict, approval_id: str, approval_ref: str, engine: str) -> dict:
    if _SERVICE is None:
        raise ApplicationError("deployment worker not configured", type="NotConfigured", non_retryable=True)
    try:
        return _SERVICE.publish(case_id, ref, approval_id, approval_ref, engine, mode="shadow")
    except (errors.PolicyViolation, errors.ApprovalInvalid, errors.NotFound, errors.SchemaFailure) as e:
        raise ApplicationError(f"{type(e).__name__}: {str(e)[:300]}", type=type(e).__name__,
                               non_retryable=True) from None


ACTIVITIES = [publish_rule]


def build_worker(client, executor):  # pragma: no cover - needs Temporal
    from temporalio.worker import Worker
    return Worker(client, task_queue=TQ_DEPLOY, activities=ACTIVITIES, activity_executor=executor)
