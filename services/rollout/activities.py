"""Governance and monitor activities of the rollout (P9.2 finding S2): `evaluate_gates`, `monitor_check` and
`record_rollout_audit`. Without a worker for them `RolloutWorkflow` could not run under Temporal.

Queues: `evaluate_gates` and `record_rollout_audit` run on `governance`, `monitor_check` on `monitor`. None of them
can reach a rule engine (invariant 1): they decide, observe and record; only the deployment zone activates.

Stage names: the rollout plan names its stages `shadow`, `canary-1`, `canary-10`, ..., `live`; the Rego policy knows
`shadow`, `canary`, `live`. `stage_target` maps one to the other (anything else is refused, never guessed).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from temporalio import activity
from temporalio.exceptions import ApplicationError

from services.contracts import errors
from services.contracts.models import AuditEvent

from . import monitor as monitor_rules

TQ_MONITOR, TQ_GOVERNANCE = "monitor", "governance"


def stage_target(stage: str) -> str:
    if stage == "shadow" or stage == "live":
        return stage
    if stage.startswith("canary-") and stage[7:].isdigit():
        return "canary"
    raise errors.SchemaFailure(f"unknown rollout stage {stage!r}")


def completed_since_last_resume(history: list[str]) -> list[str]:
    """Stage names the CURRENT attempt has finished (history is appended when a stage starts, and the gate for the
    next stage runs only after the previous one dwelled). Anything before the last `resumed` is a rolled-back try."""
    cut = max((i for i, h in enumerate(history) if h == "resumed"), default=-1)
    return [h for h in history[cut + 1:] if h not in ("rolled_back", "rollback_unverified", "abandoned")]


@dataclass
class Observation:
    alerts: int
    records: int
    adapter_ok: bool = True


@dataclass
class RolloutContext:
    registry: object                                     # Registry (impact report, approval pack)
    audit: object                                        # AuditLog
    gates: object                                        # OpaGates; any error is a denial
    approvers_of: Callable[[str], list[str]]             # rule hash -> distinct approver ids (ApprovalService)
    acknowledged_of: Callable[[str], list[str]]          # rule hash -> guardrail flags a human acknowledged
    observe: Callable[[str, str], Observation]           # (rule hash, stage) -> traffic seen at this stage
    tolerance: Decimal = Decimal("0.25")
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


_CTX: RolloutContext | None = None


def configure(ctx: RolloutContext | None) -> None:
    global _CTX
    _CTX = ctx


def _ctx() -> RolloutContext:
    if _CTX is None:
        raise ApplicationError("rollout worker not configured", type="NotConfigured", non_retryable=True)
    return _CTX


def gate_document(registry, approvers_of, acknowledged_of, rule_hash: str, stage: str, completed: list[str],
                  pack_id: str) -> dict:
    """The OPA input for `prod_gates` and `risk_tiers`, built from registry facts, never from the caller's claims.
    Shared by the `evaluate_gates` activity and the API's stage approval (how many distinct approvers a stage needs)."""
    pack = registry.get_approval_pack(pack_id)
    if pack.rule.rule_hash != rule_hash:
        raise errors.PolicyViolation("approval pack is for another rule hash")
    flags: list[str] = []
    for impact_id in pack.lineage.impacts:
        rep = registry.get_impact_report(impact_id)
        if rep.rule_hash == rule_hash:
            flags += rep.guardrail_flags
    summary = pack.impact_summary or {}
    return {
        "target_stage": stage_target(stage),
        "rule": {"shadow_completed": "shadow" in completed,
                 "canary_completed": any(s.startswith("canary-") for s in completed)},
        "guardrail_flags": sorted(set(flags)),
        "acknowledged_flags": sorted(acknowledged_of(rule_hash)),
        "approvers": sorted(approvers_of(rule_hash)),
        "risk_inputs": {"critic_high": sum(1 for f in pack.critic_findings
                                          if f.lower().startswith(("high", "critical"))),
                        "new_rule": bool(summary.get("new_rule", True)),
                        # unknown criticality counts as critical (fail closed)
                        "critical": bool(summary.get("critical", True))},
    }


@activity.defn(name="evaluate_gates")
def evaluate_gates(case_id: str, rule_hash: str, stage: str, history: list[str], pack_id: str) -> dict:
    ctx = _ctx()
    try:
        doc = gate_document(ctx.registry, ctx.approvers_of, ctx.acknowledged_of, rule_hash, stage,
                            completed_since_last_resume(history), pack_id)
        res = ctx.gates.prod_gate(doc)          # fails closed: an OPA error is a denial with a reason
    except (errors.ContractError, ValueError) as e:
        raise ApplicationError(f"{type(e).__name__}: {str(e)[:300]}", type=type(e).__name__,
                               non_retryable=True) from None
    ctx.audit.append(AuditEvent(ts=ctx.clock(), actor="svc:governance", actor_role="governance", case_id=case_id,
                                action="gate.evaluated", object_ref=f"rule:{rule_hash[:23]}",
                                detail={"stage": stage, "allow": res.allow, "risk_tier": res.risk_tier,
                                        "reasons_count": len(res.reasons)}))
    return {"allow": res.allow, "reasons": res.reasons, "risk_tier": res.risk_tier,
            "required_approvals": res.required_approvals}


@activity.defn(name="monitor_check")
def monitor_check(case_id: str, rule_hash: str, stage: str, expected_rate: str) -> dict:
    """`expected_rate` is the backtest fire rate (a decimal string; money-like values are never floats). A source that
    raises, or no expected rate, is an UNHEALTHY result (a monitor that cannot see is not a green light)."""
    ctx = _ctx()
    try:
        obs = ctx.observe(rule_hash, stage)
        if obs.records <= 0:      # nothing seen is not a green light
            return {"healthy": False, "breaches": ["no traffic observed"], "metrics": {"records": 0}}
        return monitor_rules.check(alerts=obs.alerts, records=obs.records, expected_rate=Decimal(expected_rate),
                                   tolerance=ctx.tolerance, adapter_ok=obs.adapter_ok)
    except Exception as e:  # noqa: BLE001 - fail closed: unknown = unhealthy, never an exception that retries green
        return {"healthy": False, "breaches": [f"monitor unavailable ({type(e).__name__})"], "metrics": {}}


@activity.defn(name="record_rollout_audit")
def record_rollout_audit(case_id: str, action: str, detail: dict) -> None:
    ctx = _ctx()
    try:
        ctx.audit.append(AuditEvent(ts=ctx.clock(), actor="svc:rollout", actor_role="governance", case_id=case_id,
                                    action=action if action.startswith(("deploy.", "stage.")) else f"stage.{action}",
                                    object_ref=f"case:{case_id}", detail=detail))
    except ValueError as e:
        raise ApplicationError(f"SchemaFailure: {str(e)[:300]}", type="SchemaFailure", non_retryable=True) from None


GOVERNANCE_ACTIVITIES = [evaluate_gates, record_rollout_audit]
MONITOR_ACTIVITIES = [monitor_check]
