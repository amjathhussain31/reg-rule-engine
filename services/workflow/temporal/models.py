"""Small, serialisable workflow inputs and outputs. Large artefacts travel by reference (IDs, hashes)."""
from __future__ import annotations

from dataclasses import dataclass, field

TQ_ORCHESTRATION = "case-orchestration"
TQ_AGENTS_LIGHT = "agents-light"
TQ_AGENTS_GPU = "agents-gpu"
TQ_BACKTEST = "backtest"
TQ_DEPLOY = "deploy"  # served ONLY by workers in the deployment zone; no worker in this package polls it


@dataclass
class CaseInput:
    case_id: str
    circular_id: str
    requested_by: str  # the maker; cannot approve their own case
    source: str = ""  # document reference in the worker's document store (P6.1)


@dataclass
class Decision:
    approver: str
    decision: str  # approve | reject | changes
    rule_hash: str  # the exact rule content the approver reviewed
    comment: str = ""


@dataclass
class CaseResult:
    case_id: str
    status: str  # NotApplicable | NeedsHuman | NoObligations | NoRuleDrafted | RuleInvalid | Approved | Rejected | ...
    rule_hash: str | None = None
    backtest: dict = field(default_factory=dict)
    approver: str | None = None
    pack_id: str | None = None
    impact_id: str | None = None
