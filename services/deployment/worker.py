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


def _receipt(d: dict):
    from services.contracts.models import Receipt
    return Receipt.model_validate(d)


@activity.defn(name="activate_rule")
def activate_rule(receipt: dict, mode: str, percent: int, approval_ref: str = "") -> None:
    if _SERVICE is None:
        raise ApplicationError("deployment worker not configured", type="NotConfigured", non_retryable=True)
    try:
        _SERVICE.activate(_receipt(receipt), mode, percent, approval_ref)
    except (errors.PolicyViolation, errors.ApprovalInvalid, errors.NotFound, errors.SchemaFailure) as e:
        raise ApplicationError(f"{type(e).__name__}: {str(e)[:300]}", type=type(e).__name__,
                               non_retryable=True) from None


@activity.defn(name="deactivate_rule")
def deactivate_rule(receipt: dict, approval_ref: str = "") -> bool:
    """Rollback primitive; True only when verified: no pointer of the artefact is left in the rule's history."""
    if _SERVICE is None:
        raise ApplicationError("deployment worker not configured", type="NotConfigured", non_retryable=True)
    try:
        return _SERVICE.deactivate(_receipt(receipt), approval_ref)
    except (errors.PolicyViolation, errors.ApprovalInvalid, errors.NotFound, errors.SchemaFailure) as e:
        raise ApplicationError(f"{type(e).__name__}: {str(e)[:300]}", type=type(e).__name__,
                               non_retryable=True) from None


ACTIVITIES += [activate_rule, deactivate_rule]
