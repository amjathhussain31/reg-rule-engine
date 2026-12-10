"""Interfaces between components (Master Context 27.6, ICD-1 to ICD-8), as runtime-checkable Protocols.

Only `Registry` (ICD-1) and `AuditLog` (ICD-8) get fakes in P1.1; the others are signatures that their providers
implement later. Errors are the taxonomy in `errors.py` (e.g. `NotFound`, `Conflict`, `GroundingFailure`).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from services.registry.labels import Label
from services.registry.models import Circular, Clause, Obligation

from .models import (
    ApprovalPack,
    ApprovalToken,
    AuditEvent,
    CaseInfo,
    ChatResult,
    Decision,
    GateInput,
    GateResult,
    ImpactReport,
    Lineage,
    Mapping,
    PolicyHit,
    Receipt,
    RuleDiff,
    RuleRef,
    SnapshotPin,
    ValidationReport,
)


@runtime_checkable
class Registry(Protocol):
    """ICD-1 registry and persistence. Rule versions are immutable (invariant 6); lineage is queryable (invariant 3)."""

    def put_case(self, case: CaseInfo) -> str:
        """Creates the case that rules, mappings, impact reports, packs and approvals belong to, and returns its id.
        It records who requested it and who authored the work, which the maker-checker rules (invariant 4) need.
        Same content is idempotent; a different requester or author for an existing id raises Conflict."""
        ...

    def get_case(self, case_id: str) -> CaseInfo: ...

    def put_circular(self, circular: Circular) -> None: ...
    def get_circular(self, circular_id: str) -> Circular: ...
    def get_clause(self, clause_id: str) -> Clause: ...

    def put_obligations(self, case_id: str, items: Sequence[Obligation]) -> list[str]:
        """Stores obligations. Raises GroundingFailure unless every one passes `check_grounding` (invariant 2)."""
        ...

    def get_obligations(self, ids: Sequence[str]) -> list[Obligation]: ...

    def put_mapping(self, case_id: str, mapping: Mapping, label: Label = Label.INTERNAL) -> str: ...
    def get_mappings(self, ids: Sequence[str]) -> list[Mapping]: ...

    def put_rule_version(self, rule: dict, case_id: str, author: str) -> RuleRef:
        """Validates and stores an immutable rule version. Same id+version+hash is idempotent; a different hash
        for an existing id+version raises Conflict."""
        ...

    def get_rule_version(self, ref: RuleRef) -> dict: ...

    def list_rules(self, *, rule_id: str | None = None, status: str | None = None,
                   queue: str | None = None) -> list[RuleRef]:
        """Refs of the stored rule versions, ordered by (rule id, version), optionally filtered by rule id, by the
        `status` and by the alert `queue` written in the stored content (the first stored copy; the hash ignores
        status). Read the content with `get_rule_version`. Used by the overlap, shadowing and conflict checks."""
        ...

    def put_snapshot_pin(self, pin: SnapshotPin) -> str:
        """Records (snapshot hash, label, synthetic) for a snapshot id and returns the id. Same content is idempotent;
        anything different for a known id raises Conflict (a snapshot is immutable, so is its pin). The label of a real
        (non-synthetic) snapshot must be RESTRICTED (spec 5.1)."""
        ...

    def get_snapshot_pin(self, snapshot_id: str) -> SnapshotPin: ...

    def put_impact_report(self, report: ImpactReport, case_id: str) -> str: ...
    def get_impact_report(self, impact_id: str) -> ImpactReport: ...

    def put_approval_pack(self, pack: ApprovalPack) -> str: ...
    def get_approval_pack(self, pack_id: str) -> ApprovalPack: ...

    def record_approval(self, case_id: str, ref: RuleRef, decision: Decision) -> str:
        """Records a decision and returns `approval:<uuid>`. The decision's rule_hash must equal `ref.rule_hash`.

        An `approve` by the rule's author (compared case-insensitively) raises PolicyViolation. The requester is
        not known here: that check belongs to the workflow and OPA (P7.1)."""
        ...

    def record_deployment(self, case_id: str, receipt: Receipt, approval_id: str) -> str: ...

    def label_of(self, artifact_id: str) -> Label: ...
    def set_label(self, artifact_id: str, label: Label) -> None: ...

    def lineage(self, ref: RuleRef) -> Lineage: ...


@runtime_checkable
class PolicyIndex(Protocol):
    """Provided by the agent side (P4.4) over tables the registry creates."""

    def search(self, query: str, k: int, label_max: Label) -> list[PolicyHit]: ...


@runtime_checkable
class RuleService(Protocol):
    """ICD-3."""

    def validate(self, rule: dict) -> ValidationReport: ...
    def diff(self, a: RuleRef, b: RuleRef) -> RuleDiff: ...
    def backtest(self, ref: RuleRef, snapshot_id: str) -> ImpactReport: ...


@runtime_checkable
class SnapshotStore(Protocol):
    def list(self) -> list[str]: ...
    def meta(self, snapshot_id: str) -> dict: ...  # id, hash, record count, masking level, fields available


@runtime_checkable
class GatePolicy(Protocol):
    """ICD-5, OPA-backed."""

    def evaluate(self, gate_input: GateInput) -> GateResult: ...


@runtime_checkable
class EvidencePackBuilder(Protocol):
    def build(self, case_id: str, rule: RuleRef, impact_id: str) -> ApprovalPack: ...


@runtime_checkable
class ApprovalService(Protocol):
    def issue(self, case_id: str, decision: Decision, actor: str) -> ApprovalToken: ...


@runtime_checkable
class TokenVerifier(Protocol):
    def verify(self, token: ApprovalToken, expected_rule_hash: str, engine: str, now: datetime) -> None:
        """Raises ApprovalInvalid unless the token is valid for exactly this rule hash and engine (invariant 4)."""
        ...


@runtime_checkable
class GatewayClient(Protocol):
    """ICD-6. Agents call models only through the gateway; they never hold provider keys."""

    def chat(
        self, task: str, input_artifacts: Sequence[str], messages: Sequence[dict],
        exclude_families: Sequence[str] = (),
    ) -> ChatResult: ...


@runtime_checkable
class AuditLog(Protocol):
    """ICD-8. `append` is hash-chained in the real implementation (P1.5)."""

    def append(self, event: AuditEvent) -> str: ...  # returns the event hash
