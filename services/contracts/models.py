"""Shared models (Master Context 27.3). Pydantic v2, `extra="forbid"`; JSON Schemas are generated from these.

Conventions (27.2): IDs are `<kind>:<key>`, hashes `sha256:<64 hex>`, times are timezone-aware UTC, money and
ratios are Decimal (serialised as strings), never float. The one deliberate float is `MonitorResult.metrics`
(not money, not hashed). `Clause`, `Circular` and `Obligation` stay in `services.registry.models` and are
re-exported here.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    WithJsonSchema,
    model_validator,
)

from services.registry.labels import Label
from services.registry.models import Circular, Clause, Obligation  # noqa: F401  (re-exported)

from . import ids


class _Strict(BaseModel):
    # frozen: a validated contract object cannot be edited afterwards (nested dicts and lists are still mutable,
    # so anything that persists or hashes an object must re-validate it, as the audit log does).
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- reusable field types -------------------------------------------------------------------------------------

def _id_of(kind: str):
    return Annotated[str, AfterValidator(lambda v: str(ids.parse_id(v, kind=kind))),
                     WithJsonSchema({"type": "string", "pattern": f"^{kind}:\\S+$"})]


def _hash(v: str) -> str:
    try:
        return ids.check_hash(v)
    except ids.IdError as e:
        raise ValueError(str(e)) from e


Hash = Annotated[str, AfterValidator(_hash),
                 WithJsonSchema({"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"})]
CircularId, ClauseId, ObligationId = _id_of("circular"), _id_of("clause"), _id_of("obligation")
MappingId, ImpactId, PackId = _id_of("mapping"), _id_of("impact"), _id_of("pack")
SnapshotId, RuleArtifactId = _id_of("snapshot"), _id_of("rule")


_DEC_RE = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_UNIT_RE = re.compile(r"0(\.[0-9]+)?|1(\.0+)?")


def _dec_in(v: Any) -> Any:
    """Accept only a plain decimal string (the same pattern the JSON Schema advertises) or a finite Decimal."""
    if isinstance(v, Decimal) and v.is_finite():
        return v
    if isinstance(v, str) and _DEC_RE.fullmatch(v):
        return v
    raise ValueError("expected a plain decimal string such as '0.025' (no floats, ints, exponents, NaN or spaces)")


def _unit_in(v: Any) -> Any:
    if isinstance(v, str) and not _UNIT_RE.fullmatch(v):
        raise ValueError("expected a decimal string between 0 and 1")
    return _dec_in(v)


def _plain(v: Decimal) -> str:
    """One canonical text per value (no exponent form), so serialised reports hash the same way every time.
    Anything that is not a Decimal (a float slipped in by editing an object after validation) is an error, not
    something to quietly format."""
    if not isinstance(v, Decimal):
        raise ValueError(f"expected a Decimal, got {type(v).__name__}")
    return format(v, "f")


# Decimals travel as strings: the schema says so and a JSON number is rejected (never a float).
Dec = Annotated[Decimal, BeforeValidator(_dec_in), PlainSerializer(_plain, return_type=str),
                WithJsonSchema({"type": "string", "pattern": r"^-?[0-9]+(\.[0-9]+)?$"})]
Unit = Annotated[Decimal, BeforeValidator(_unit_in), Field(ge=0, le=1),
                 PlainSerializer(_plain, return_type=str),  # confidence and score, 0..1
                 WithJsonSchema({"type": "string", "pattern": r"^(0(\.[0-9]+)?|1(\.0+)?)$"})]


def _check_free(value: dict[str, Any]) -> dict[str, Any]:
    """Free-form dicts that carry impact and money figures: no floats anywhere inside (27.2)."""
    def walk(v: Any, path: str) -> None:
        if isinstance(v, float):
            raise ValueError(f"{path}: floats are not allowed; use decimal strings")
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{path}.{k}")
        elif isinstance(v, (list, tuple, set, frozenset)):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")

    walk(value, "value")
    return value


Free = Annotated[dict[str, Any], AfterValidator(_check_free)]


def _utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return v.astimezone(UTC)


Utc = Annotated[datetime, AfterValidator(_utc)]


def _label_in(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return Label.parse(v)
        except KeyError:
            raise ValueError(f"unknown label {v!r}; expected PUBLIC, INTERNAL or RESTRICTED") from None
    return v


LabelName = Annotated[Label, BeforeValidator(_label_in), PlainSerializer(lambda v: v.name, return_type=str)]


# ---- rules and validation -------------------------------------------------------------------------------------

class RuleRef(_Strict):
    rule_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    rule_hash: Hash


class Diagnostic(_Strict):
    code: str
    severity: Literal["error", "warning", "info"]
    message: str
    path: str | None = None  # JSON pointer


class ValidationReport(_Strict):
    ok: bool
    rule_hash: Hash | None = None  # required when ok
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    lint: list[Diagnostic] = Field(default_factory=list)

    @model_validator(mode="after")
    def _hash_when_ok(self):
        if self.ok and self.rule_hash is None:
            raise ValueError("a passing validation report must carry the rule_hash")
        return self


class RuleDiff(_Strict):
    before: RuleRef
    after: RuleRef
    changed_fields: list[str] = Field(default_factory=list)
    semantic_summary: str = ""
    conflicts: list[str] = Field(default_factory=list)


# ---- extraction, applicability, mapping -----------------------------------------------------------------------

class CircularRef(_Strict):
    circular_id: CircularId
    content_hash: Hash
    clause_count: int = Field(ge=0)


class ApplicabilityReason(_Strict):
    clause_id: ClauseId
    confidence: Unit
    profile_fields_used: list[str] = Field(default_factory=list)


class Applicability(_Strict):
    circular_id: CircularId
    verdict: Literal["applies", "not_applies", "ambiguous"]
    reasons: list[ApplicabilityReason] = Field(default_factory=list)
    # P5.3: the circular's own status (ingestion, from its watermark) and who decided the verdict
    status: Literal["live", "withdrawn", "subsumed"] = "live"
    parent_ref: str | None = Field(default=None, max_length=200)  # SUBSUMED: the circular it now lives in
    decided_by: Literal["rules", "llm"] = "rules"
    explanation: str = Field(default="", max_length=2000)


class ClarificationRequest(_Strict):
    id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    question: str
    clause_ids: list[ClauseId] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)
    blocking: bool = False


class ObligationSetRef(_Strict):
    obligation_ids: list[ObligationId]
    clarifications: list[ClarificationRequest] = Field(default_factory=list)


class Mapping(_Strict):
    id: MappingId
    obligation_id: ObligationId
    verdict: Literal["COVERED", "PARTIAL", "GAP", "CONFLICT", "NON_AUTOMATABLE"]
    policy_clause_ids: list[str] = Field(default_factory=list)
    policy_hashes: list[Hash] = Field(default_factory=list)
    rule_ids: list[RuleArtifactId] = Field(default_factory=list)
    explanation: str = ""
    required_fields: list[str] = Field(default_factory=list)
    backtestable: bool


class PolicyHit(_Strict):
    chunk_id: str
    policy_clause_id: str
    policy_hash: Hash
    score: Unit
    label: LabelName


# ---- backtest and impact --------------------------------------------------------------------------------------

class FireDelta(_Strict):
    current_rule_hash: Hash
    fires_delta: int
    fire_rate_delta: Dec


class SegmentStat(_Strict):
    segment: str
    records: int = Field(ge=0)
    fires: int = Field(ge=0)
    fire_rate: Dec


class MaskedAlert(_Strict):
    record_ref: str  # masked reference, never a raw identifier
    fields: dict[str, str] = Field(default_factory=dict)  # already-masked values


class ImpactReport(_Strict):
    id: ImpactId
    rule_hash: Hash
    snapshot_id: SnapshotId
    snapshot_hash: Hash
    engine_version: str = Field(min_length=1)
    records: int = Field(ge=0)
    fires: int = Field(ge=0)
    fire_rate: Dec
    delta_vs_current: FireDelta | None = None
    by_segment: list[SegmentStat] = Field(default_factory=list)
    top_new_alerts: list[MaskedAlert] = Field(default_factory=list)
    guardrail_flags: list[str] = Field(default_factory=list)
    result_hash: Hash  # pinned to (rule hash, snapshot hash, engine version): invariant 5
    label: LabelName


# ---- governance -----------------------------------------------------------------------------------------------

class CaseInfo(_Strict):
    id: str = Field(min_length=1)
    requested_by: str = Field(min_length=1)
    author: str = Field(min_length=1)


class SnapshotPin(_Strict):
    """What the registry remembers about a backtest snapshot, OUTSIDE the snapshot's own files: its content hash, its
    label and whether it is synthetic. A backtester refuses a snapshot whose `meta.json` disagrees, so someone who edits
    and re-hashes `meta.json` cannot turn real data into "synthetic" or lower its label. Immutable once stored."""

    snapshot_id: SnapshotId
    snapshot_hash: Hash
    label: LabelName
    synthetic: bool
    expires_at: AwareDatetime | None = None  # retention is pinned too: a forged file cannot extend it


class RuleGateInfo(_Strict):
    ref: RuleRef
    risk_inputs: Free = Field(default_factory=dict)


class Actor(_Strict):
    id: str = Field(min_length=1)
    roles: list[str] = Field(default_factory=list)


class GateInput(_Strict):
    case: CaseInfo
    rule: RuleGateInfo
    impact_summary: Free = Field(default_factory=dict)
    guardrail_flags: list[str] = Field(default_factory=list)
    actor: Actor
    environment: str


class GateResult(_Strict):
    allow: bool
    reasons: list[str] = Field(default_factory=list)
    risk_tier: Literal["low", "medium", "high"]
    required_approvals: int = Field(ge=0)


class Lineage(_Strict):
    """clause -> obligation -> policy -> rule -> backtest -> approval -> deployment (invariant 3)."""

    rule: RuleRef
    clauses: list[ClauseId] = Field(default_factory=list)
    obligations: list[ObligationId] = Field(default_factory=list)
    policy_clause_ids: list[str] = Field(default_factory=list)
    mappings: list[MappingId] = Field(default_factory=list)
    impacts: list[ImpactId] = Field(default_factory=list)
    approvals: list[str] = Field(default_factory=list)  # approval:<uuid>
    deployments: list[str] = Field(default_factory=list)  # deployment:<uuid>


class ApprovalPack(_Strict):
    id: PackId
    case_id: str = Field(min_length=1)
    rule: RuleRef
    risk_rank: list[str] = Field(default_factory=list)
    lineage: Lineage
    diff: RuleDiff | None = None
    impact_summary: Free = Field(default_factory=dict)
    open_questions: list[str] = Field(default_factory=list)
    critic_findings: list[str] = Field(default_factory=list)
    label: LabelName


class Decision(_Strict):
    approver: str = Field(min_length=1)
    decision: Literal["approve", "reject", "changes"]
    rule_hash: Hash  # the exact rule content the approver reviewed
    comment: str = ""


class ApprovalClaims(_Strict):
    case_id: str = Field(min_length=1)
    rule_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    rule_hash: Hash  # invariant 4: the token is bound to this hash
    approver: str = Field(min_length=1)
    role: str = Field(min_length=1)
    target_engines: list[str] = Field(min_length=1)
    max_stage: Literal["shadow", "canary", "live"]
    issued_at: Utc
    expires_at: Utc
    nonce: str = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self):
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be after issued_at")
        return self


class ApprovalToken(_Strict):
    token: SecretStr  # opaque signed string; never logged, never in a repr
    claims: ApprovalClaims


# ---- deployment and rollout -----------------------------------------------------------------------------------

class Receipt(_Strict):
    engine: str
    artifact_id: str
    rule_hash: Hash
    published_at: Utc
    status: Literal["PUBLISHED", "ACTIVE", "INACTIVE", "FAILED", "UNSUPPORTED"]


class RolloutStage(_Strict):
    name: str
    percent: int = Field(ge=0, le=100)
    min_dwell: str  # duration text, e.g. "1h"
    check_interval: str


class RolloutPlan(_Strict):
    stages: list[RolloutStage] = Field(min_length=1)
    tolerances: dict[str, Dec] = Field(default_factory=dict)
    breach_rules: list[str] = Field(default_factory=list)


class MonitorResult(_Strict):
    healthy: bool
    breaches: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)  # the only float in the contracts: not money, not hashed


# ---- audit ----------------------------------------------------------------------------------------------------

# ICD-8: required action values, by emitter. Stage transitions are `stage.<name>`.
AUDIT_ACTIONS = frozenset({
    "case.received", "obligations.extracted", "mapping.created", "rule.drafted",
    "rule.validated", "backtest.completed", "deploy.published", "deploy.activated", "deploy.halted",
    "deploy.rolled_back", "pack.built", "gate.evaluated", "approval.decided", "token.issued", "auth.denied",
    "policy.denied", "model.call",
})
# Audit `detail` carries references, never content or secrets (27.2). Keys are normalised (lower-case, no "-", "_" or
# spaces). STRONG parts (secrets) always reject. CONTENT parts (document text and the like) reject too, except keys
# that end in hash, id or count AND whose value really is a hash, a short identifier or an integer.
_KEY_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# Always rejected (secrets), wherever they appear in the normalised key.
_STRONG_PARTS = ("token", "secret", "password", "apikey", "privatekey", "signingkey", "accesskey", "authoriz",
                 "bearer", "credential")
_CONTENT_PARTS = ("prompt", "text", "content", "document", "body", "message", "span", "excerpt", "quote")
_COUNT_SUFFIXES = ("tokens", "tokencount")  # model.call records `tokens` (9.6): fine, if it is a number
_KEY_REFERENCES = ("idempotencykey", "cachekey")  # fine, if the value is a short identifier
_MAX_DETAIL_STR = 512
_MAX_DETAIL_BYTES = 4096


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _short_id(v: Any) -> bool:
    return isinstance(v, str) and 0 < len(v) <= 128 and not any(c.isspace() for c in v)


def _check_detail_key(key: Any, value: Any) -> None:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise ValueError(f"audit detail key {key!r:.40} must match [A-Za-z0-9_.-]{{1,64}}")
    n = re.sub(r"[-_.\s]", "", key.lower())
    if n.endswith(_COUNT_SUFFIXES):
        if _is_int(value):
            return
        raise ValueError(f"audit detail key {key!r} must hold a number")
    if any(part in n for part in _STRONG_PARTS):
        raise ValueError(f"audit detail key {key!r} is not allowed (secrets)")
    segments = [x.lower() for x in re.split(r"[-_.]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)) if x]
    if "key" in segments:  # a bare "key" segment: only the known reference keys, and only with a short id
        if n in _KEY_REFERENCES and _short_id(value):
            return
        raise ValueError(f"audit detail key {key!r} is not allowed (keys are secrets unless a known reference)")
    if any(part in n for part in _CONTENT_PARTS):
        if n.endswith("hash") and isinstance(value, str) and ids.is_hash(value):
            return
        if n.endswith("id") and _short_id(value):
            return
        if n.endswith("count") and _is_int(value):
            return
        raise ValueError(f"audit detail key {key!r} is not allowed (documents, prompts); references only")


def _check_detail(detail: dict[str, Any]) -> dict[str, Any]:
    def walk(v: Any, path: str) -> None:
        if isinstance(v, float):
            raise ValueError(f"audit detail {path}: floats are not allowed")
        if not isinstance(v, (str, int, bool, type(None), dict, list, tuple)):
            raise ValueError(f"audit detail {path}: only JSON values are allowed, not {type(v).__name__}")
        if isinstance(v, str) and len(v) > _MAX_DETAIL_STR:
            raise ValueError(f"audit detail {path}: string over {_MAX_DETAIL_STR} chars looks like document text")
        if isinstance(v, dict):
            for k, x in v.items():
                _check_detail_key(k, x)
                walk(x, f"{path}.{k}")
        elif isinstance(v, (list, tuple)):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")

    walk(detail, "detail")
    if len(json.dumps(detail)) > _MAX_DETAIL_BYTES:
        raise ValueError(f"audit detail is over {_MAX_DETAIL_BYTES} bytes in total")
    return detail


class AuditEvent(_Strict):
    ts: Utc
    actor: str = Field(min_length=1)
    actor_role: str = Field(min_length=1)
    case_id: str | None = None
    action: str
    object_ref: str = Field(min_length=1)
    before_hash: Hash | None = None
    after_hash: Hash | None = None
    detail: Annotated[dict[str, Any], AfterValidator(_check_detail)] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known_action(self):
        if self.action not in AUDIT_ACTIONS and not self.action.startswith("stage."):
            raise ValueError(f"unknown audit action {self.action!r}")
        return self


# ---- gateway --------------------------------------------------------------------------------------------------

class ChatResult(_Strict):
    content: str
    model_used: str
    data_class: LabelName


SHARED_MODELS: dict[str, type[BaseModel]] = {
    c.__name__: c
    for c in (
        RuleRef, Diagnostic, ValidationReport, RuleDiff, CircularRef, ApplicabilityReason, Applicability,
        ClarificationRequest, ObligationSetRef, Mapping, PolicyHit, FireDelta, SegmentStat, MaskedAlert,
        ImpactReport, CaseInfo, RuleGateInfo, Actor, GateInput, GateResult, Lineage, ApprovalPack, Decision,
        ApprovalClaims, ApprovalToken, Receipt, RolloutStage, RolloutPlan, MonitorResult, AuditEvent, ChatResult,
    )
}
