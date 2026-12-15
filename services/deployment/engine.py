"""Engine adapter contract (spec 6.8) and the sandbox engine (P6.5), the reference and demo target.

Only `services/deployment` reaches rule engines (invariant 1). The sandbox engine runs the Python reference evaluator
(spec 6.5 semantics, exactly); a rule it cannot run exactly is `UNSUPPORTED`, never approximated.

Rollback is a pointer flip (invariant 6): artefacts are immutable and keyed by rule hash; each rule id has an active
pointer with a history, and `deactivate` moves the pointer back to the previous artefact (or to none).
Shadow mode evaluates and records what WOULD fire, but raises no alert to any queue.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from services.contracts import errors
from services.contracts.models import ApprovalClaims, Receipt
from services.rules.dsl.canonical import canonical_json, rule_hash
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.schema import validate_rule

MODES = ("shadow", "canary", "live")


@dataclass(frozen=True)
class Capabilities:
    dsl_versions: tuple[str, ...]
    aggregates: tuple[str, ...]
    windows: tuple[str, ...]
    modes: tuple[str, ...]


@dataclass(frozen=True)
class EngineArtifact:
    engine: str
    rule_id: str
    version: int
    rule_hash: str
    body: str   # engine-native form (sandbox: canonical DSL JSON)


@dataclass
class Health:
    ok: bool
    detail: str = ""


class EngineAdapter(Protocol):
    name: str
    def capabilities(self) -> Capabilities: ...
    def translate(self, rule: dict) -> EngineArtifact: ...
    def validate(self, artifact: EngineArtifact) -> list[str]: ...
    def publish(self, artifact: EngineArtifact, claims: ApprovalClaims) -> Receipt: ...
    def activate(self, receipt: Receipt, mode: str, scope: str) -> None: ...
    def deactivate(self, receipt: Receipt) -> None: ...
    def health(self) -> Health: ...


class Unsupported(errors.ContractError):
    """The engine cannot express this rule EXACTLY: never approximate (spec 2, 6.8)."""


@dataclass
class _Pointer:
    rule_hash: str
    mode: str
    scope: str


@dataclass
class SandboxEngine:
    """The engine itself: immutable artefacts, an active pointer per rule id with its history, shadow log."""
    artifacts: dict[str, EngineArtifact] = field(default_factory=dict)
    active: dict[str, list[_Pointer]] = field(default_factory=dict)       # rule id -> pointer history (last = live)
    shadow_log: list[tuple[str, str]] = field(default_factory=list)       # (rule hash, txn id) would-fire, no alert
    alerts: list[tuple[str, str]] = field(default_factory=list)           # (rule hash, txn id) raised

    def run(self, records: list[dict]) -> None:
        """Shadow: log only. Canary at N%: customers whose stable bucket is < N get the canary version, everyone
        else the previous LIVE version (if any). Live: everyone."""
        for history in self.active.values():
            if not history:
                continue
            top = history[-1]
            prev_live = next((p for p in reversed(history[:-1]) if p.mode == "live"), None)
            fired = self._fires(top.rule_hash, records)
            if top.mode == "shadow":
                self.shadow_log += [(top.rule_hash, t) for t in fired]
                if prev_live:
                    self.alerts += [(prev_live.rule_hash, t) for t in self._fires(prev_live.rule_hash, records)]
                continue
            pct = _pct(top.scope) if top.mode == "canary" else 100
            in_canary = {r["txn.id"] for r in records if bucket(r.get("customer_id")) < pct}
            self.alerts += [(top.rule_hash, t) for t in fired if t in in_canary]
            if prev_live:
                self.alerts += [(prev_live.rule_hash, t) for t in self._fires(prev_live.rule_hash, records)
                                if t not in in_canary]

    def _fires(self, rule_hash: str, records: list[dict]) -> list[str]:
        compiled = validate_rule(_body(self.artifacts[rule_hash]))
        return [t for t, f in sorted(evaluate_rule(compiled, records).items()) if f]


def bucket(customer_id) -> int:
    """Stable canary bucket 0..99 from the customer id (same customer, same bucket, every engine and run)."""
    import hashlib
    return int(hashlib.sha256(str(customer_id).encode()).hexdigest()[:8], 16) % 100


def _pct(scope: str) -> int:
    if scope.startswith("pct:") and scope[4:].isdigit() and 0 <= int(scope[4:]) <= 100:
        return int(scope[4:])
    return 100 if scope == "all" else 0


def _body(a: EngineArtifact) -> dict:
    import json
    return json.loads(a.body)


class SandboxAdapter:
    name = "sandbox"

    def __init__(self, engine: SandboxEngine | None = None, clock=lambda: datetime.now(UTC)):
        self.engine, self.clock = engine or SandboxEngine(), clock
        # Activities run on worker threads and the traffic feed iterates the engine: one lock guards both.
        self.lock = threading.RLock()

    def capabilities(self) -> Capabilities:
        return Capabilities(("1.0",), ("sum", "count", "min", "max", "count_distinct"), ("sliding",), MODES)

    def translate(self, rule: dict) -> EngineArtifact:
        try:
            compiled = validate_rule(rule)
        except ValueError as e:
            raise errors.SchemaFailure(f"rule does not validate: {str(e).splitlines()[0][:200]}") from None
        r = compiled.rule
        caps = self.capabilities()
        if r.dsl_version not in caps.dsl_versions or (r.aggregate and r.aggregate.fn not in caps.aggregates):
            raise Unsupported(f"sandbox cannot run {r.dsl_version}/{r.aggregate.fn if r.aggregate else '-'} exactly")
        return EngineArtifact(self.name, r.id, r.version, rule_hash(compiled), canonical_json(compiled))

    def validate(self, artifact: EngineArtifact) -> list[str]:
        problems = []
        if artifact.engine != self.name:
            problems.append("artefact is for another engine")
        try:
            if rule_hash(validate_rule(_body(artifact))) != artifact.rule_hash:
                problems.append("artefact body does not hash to its rule hash")
        except ValueError as e:
            problems.append(f"artefact body does not validate: {str(e)[:120]}")
        return problems

    def publish(self, artifact: EngineArtifact, claims: ApprovalClaims) -> Receipt:
        with self.lock:
            return self._publish(artifact, claims)

    def _publish(self, artifact: EngineArtifact, claims: ApprovalClaims) -> Receipt:
        """`claims` come from a token the deployment service has ALREADY verified (signature, expiry, single use).
        The adapter re-checks the binding: same rule hash, this engine (defence in depth)."""
        if claims.rule_hash != artifact.rule_hash or self.name not in claims.target_engines:
            raise errors.PolicyViolation("approval does not cover this artefact on this engine")
        if problems := self.validate(artifact):
            raise errors.SchemaFailure("; ".join(problems))
        existing = self.engine.artifacts.get(artifact.rule_hash)
        if existing is not None and existing != artifact:
            raise errors.Conflict("an artefact with this hash exists with other content")
        self.engine.artifacts[artifact.rule_hash] = artifact
        return Receipt(engine=self.name, artifact_id=f"{artifact.rule_id}@{artifact.version}",
                       rule_hash=artifact.rule_hash, published_at=self.clock(), status="PUBLISHED")

    def activate(self, receipt: Receipt, mode: str, scope: str = "all") -> None:
        with self.lock:
            self._activate(receipt, mode, scope)

    def _activate(self, receipt: Receipt, mode: str, scope: str) -> None:
        if mode not in MODES:
            raise errors.SchemaFailure(f"mode must be one of {MODES}")
        if mode == "canary" and not (scope.startswith("pct:") and 0 < _pct(scope) < 100):
            raise errors.SchemaFailure("a canary needs a scope pct:N with 0 < N < 100")
        a = self.engine.artifacts.get(receipt.rule_hash)
        if a is None:
            raise errors.NotFound("artefact not published")
        hist = self.engine.active.setdefault(a.rule_id, [])
        if hist and (hist[-1].rule_hash, hist[-1].mode, hist[-1].scope) == (a.rule_hash, mode, scope):
            return  # idempotent only for the SAME mode AND scope: a canary moving from 1% to 10% is a change
        hist.append(_Pointer(a.rule_hash, mode, scope))

    def deactivate(self, receipt: Receipt) -> None:
        with self.lock:
            self._deactivate(receipt)

    def _deactivate(self, receipt: Receipt) -> None:
        """Rollback primitive: drop the pointer to this artefact; the previous artefact (if any) is live again."""
        a = self.engine.artifacts.get(receipt.rule_hash)
        if a is None:
            raise errors.NotFound("artefact not published")
        hist = self.engine.active.get(a.rule_id, [])
        # EVERY pointer of this version, wherever it sits in the history (P9.2 review S1): a version buried under a
        # newer publish must not come back when that one is rolled back later.
        hist[:] = [p for p in hist if p.rule_hash != receipt.rule_hash]

    def holds(self, receipt: Receipt) -> bool:
        """True while any pointer of this artefact is in the rule's history (rollback verification)."""
        a = self.engine.artifacts.get(receipt.rule_hash)
        return a is not None and any(p.rule_hash == receipt.rule_hash for p in self.engine.active.get(a.rule_id, []))

    def current(self, rule_id: str) -> tuple[str, str] | None:
        hist = self.engine.active.get(rule_id) or []
        return (hist[-1].rule_hash, hist[-1].mode) if hist else None

    def health(self) -> Health:
        return Health(True, f"{len(self.engine.artifacts)} artefacts")
