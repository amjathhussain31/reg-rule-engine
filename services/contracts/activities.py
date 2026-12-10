"""Activity catalogue (Master Context 27.5): frozen names, task queues, input and output types.

Arguments carry IDs, hashes and small models only (27.2). Every activity is idempotent on
`(case_id, stage, input_hash)`; `idempotency_key` says what the input hash covers. Names and queues change only
through a `/decision`. Queue strings match `services/workflow/temporal/models.py`; the `agents-gpu` name is kept
although ADR 0001 removed local models (renaming it is a separate decision).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import (
    Applicability,
    ApprovalToken,
    AuditEvent,
    CircularRef,
    Decision,
    GateResult,
    MonitorResult,
    ObligationSetRef,
    Receipt,
    RuleRef,
    ValidationReport,
)

TQ_AGENTS_LIGHT = "agents-light"
TQ_AGENTS_GPU = "agents-gpu"
TQ_BACKTEST = "backtest"
TQ_DEPLOY = "deploy"  # served ONLY by workers in the deployment zone (invariant 1)
TQ_MONITOR = "monitor"  # new queue (27.5 marks it [P])
TQ_ANY = "any"


@dataclass(frozen=True)
class ActivitySpec:
    name: str
    queue: str
    inputs: dict[str, Any] = field(default_factory=dict)
    output: Any = None
    idempotency_key: str = ""


def _spec(name: str, queue: str, inputs: dict[str, Any], output: Any, key: str) -> tuple[str, ActivitySpec]:
    return name, ActivitySpec(name, queue, inputs, output, key)


CATALOGUE: dict[str, ActivitySpec] = dict([
    _spec("ingest_circular", TQ_AGENTS_LIGHT, {"case_id": str, "source": str}, CircularRef, "content_hash"),
    _spec("check_applicability", TQ_AGENTS_GPU, {"case_id": str, "circular_id": str}, Applicability,
          "circular hash + profile hash"),
    _spec("extract_obligations", TQ_AGENTS_GPU, {"case_id": str, "circular_id": str}, ObligationSetRef,
          "circular hash + prompt version"),
    _spec("map_policies", TQ_AGENTS_GPU, {"case_id": str, "obligation_ids": list[str]}, list[str],
          "obligation ids + policy index version"),
    _spec("author_rule", TQ_AGENTS_GPU, {"case_id": str, "mapping_ids": list[str]}, RuleRef,
          "mapping ids + prompt version"),
    _spec("validate_rule", TQ_AGENTS_LIGHT, {"ref": RuleRef}, ValidationReport, "rule hash"),
    # output is (impact_id, result_hash)
    _spec("run_backtest", TQ_BACKTEST, {"ref": RuleRef, "snapshot_id": str}, tuple[str, str],
          "rule hash + snapshot hash"),
    _spec("build_evidence_pack", TQ_AGENTS_LIGHT, {"case_id": str, "ref": RuleRef, "impact_id": str},
          tuple[str, str], "rule hash + impact id"),  # (pack_id, risk_tier)
    _spec("evaluate_gates", TQ_AGENTS_LIGHT, {"case_id": str, "pack_id": str}, GateResult, "pack id"),
    _spec("issue_approval_token", TQ_AGENTS_LIGHT, {"case_id": str, "decision": Decision}, ApprovalToken,
          "case + decision"),
    _spec("record_audit", TQ_ANY, {"event": AuditEvent}, bool, "event hash"),
    _spec("publish_rule", TQ_DEPLOY, {"token": ApprovalToken, "ref": RuleRef, "engine": str}, Receipt,
          "rule hash + engine"),
    _spec("activate_rule", TQ_DEPLOY, {"receipt": Receipt, "mode": str, "scope": str}, None,
          "receipt + mode + scope"),
    _spec("deactivate_rule", TQ_DEPLOY, {"receipt": Receipt}, None, "receipt"),
    _spec("monitor_check", TQ_MONITOR, {"rollout_id": str, "stage": str}, MonitorResult,
          "rollout + stage + tick"),
])
