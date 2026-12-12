"""Deployment service (P6.6): the ONLY code that reaches rule engines (invariant 1). Runs on the `deploy` task queue,
in the deployment zone, with the token verifier (public key) and the engine adapters.

publish_to_shadow: redeem the approval reference, verify the token (signature, rule hash, engine, expiry, single
use), re-hash the stored rule, translate, publish, activate in SHADOW only (canary/live come with the P7 rollout
gates), record the deployment against the approval (the registry re-checks that no later reject overrides it),
audit every step.
"""
from __future__ import annotations

from datetime import UTC, datetime

from services.contracts import errors
from services.contracts.models import AuditEvent, RuleRef
from services.rules.dsl.canonical import rule_hash

STAGES = ("shadow", "canary", "live")


class DeploymentService:
    def __init__(self, registry, audit, vault, verifier, adapters: dict, clock=lambda: datetime.now(UTC)):
        self.registry, self.audit, self.vault, self.verifier = registry, audit, vault, verifier
        self.adapters, self.clock = adapters, clock

    def _audit(self, case_id, action, obj, **detail):
        self.audit.append(AuditEvent(ts=self.clock(), actor="svc:deployment", actor_role="deployment",
                                     case_id=case_id, action=action, object_ref=obj, detail=detail))

    def publish(self, case_id: str, ref: dict, approval_id: str, approval_ref: str, engine: str,
                mode: str = "shadow") -> dict:
        r = RuleRef(**ref)
        adapter = self.adapters.get(engine)
        if adapter is None:
            raise errors.NotFound(f"no adapter for engine {engine!r}")
        try:
            claims = self.verifier.verify(self.vault.redeem(approval_ref), r.rule_hash, engine, self.clock())
        except errors.PolicyViolation:
            self._audit(case_id, "auth.denied", f"rule:{r.rule_id}@{r.version}", engine=engine)
            raise
        if claims.case_id != case_id or (claims.rule_id, claims.version) != (r.rule_id, r.version):
            raise errors.PolicyViolation("approval token is for another case or rule version")
        if STAGES.index(mode) > STAGES.index(claims.max_stage):
            raise errors.PolicyViolation(f"approval allows up to {claims.max_stage}, not {mode}")
        rule = self.registry.get_rule_version(r)
        if rule_hash(rule) != r.rule_hash:
            raise errors.Conflict("stored rule does not hash to the approved hash")
        artifact = adapter.translate(rule)
        receipt = adapter.publish(artifact, claims)
        self._audit(case_id, "deploy.published", f"rule:{r.rule_id}@{r.version}", engine=engine,
                    artifact_id=receipt.artifact_id)
        deployment_id = self.registry.record_deployment(case_id, receipt, approval_id)
        adapter.activate(receipt, mode, "all")
        self._audit(case_id, "deploy.activated", deployment_id, engine=engine, mode=mode)
        return {"deployment_id": deployment_id, "engine": engine, "mode": mode, "rule_hash": r.rule_hash,
                "artifact_id": receipt.artifact_id}
