"""Evidence pack builder (P6.3, spec 7.1 "Evidence Packager", ICD EvidencePackBuilder): deterministic.

The pack is what the approver reviews, so it is assembled only from stored, verified artefacts: the lineage from the
registry (clause -> obligation -> mapping -> rule -> impact), the impact numbers, a diff against the previous version
of the same rule (if any), open questions and critic findings. Its id is derived from (rule hash, impact id), so the
same inputs give the same pack and a stored pack cannot be replaced (registry rule). Its label is the maximum label of
everything it derives from (the registry computes that).
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from services.contracts import errors
from services.contracts.ids import make_id
from services.contracts.models import ApprovalPack, RuleRef
from services.rules.service import LocalRuleService

_NS = uuid.UUID("c1b7d3a2-5e4f-4a6b-8c9d-0e1f2a3b4c5d")
HIGH_FLAGS = ("VOLUME", "SEGMENT", "NOT_CROSS_CHECKED", "UNBACKTESTABLE")
FIRE_RATE_REVIEW = Decimal("0.05")   # [A] above this share of records a reviewer should look at the scope


def pack_id(ref: RuleRef, impact_id: str) -> str:
    return make_id("pack", str(uuid.uuid5(_NS, f"{ref.rule_hash}|{impact_id}")))


class PackBuilder:
    def __init__(self, registry):
        self.registry = registry

    def build(self, case_id: str, rule: RuleRef, impact_id: str, *, open_questions: list[str] | None = None,
              critic_findings: list[str] | None = None) -> ApprovalPack:
        rep = self.registry.get_impact_report(impact_id)
        if rep.rule_hash != rule.rule_hash:
            raise errors.Conflict("the impact report is for a different rule")
        lineage = self.registry.lineage(rule)
        if impact_id not in lineage.impacts:
            raise errors.Conflict("the impact report is not in the rule's lineage")
        lineage = lineage.model_copy(update={"impacts": [impact_id]})
        diff = None
        if rule.version > 1:
            prev = [r for r in self.registry.list_rules(rule_id=rule.rule_id) if r.version == rule.version - 1]
            if prev:
                diff = LocalRuleService(registry=self.registry).diff(prev[0], rule)
        summary = {"records": rep.records, "fires": rep.fires, "fire_rate": str(rep.fire_rate),
                   "snapshot_id": rep.snapshot_id, "snapshot_hash": rep.snapshot_hash,
                   "engine_version": rep.engine_version, "result_hash": rep.result_hash}
        if rep.delta_vs_current is not None:
            summary["delta_vs_current"] = rep.delta_vs_current.model_dump(mode="json")
        risks = self._risks(rep, diff, lineage, critic_findings or [])
        label = self.registry.label_of(f"rule:{rule.rule_id}@{rule.version}")
        for i in lineage.impacts:
            label = max(label, self.registry.label_of(i))
        pack = ApprovalPack(id=pack_id(rule, impact_id), case_id=case_id, rule=rule, risk_rank=risks,
                            lineage=lineage, diff=diff, impact_summary=summary,
                            open_questions=list(open_questions or []), critic_findings=list(critic_findings or []),
                            label=label)
        self.registry.put_approval_pack(pack)
        return pack

    def _risks(self, rep, diff, lineage, critic_findings: list[str]) -> list[str]:
        """The risk ranking: every line is "<high|medium|low>: <sentence a reviewer can act on>", highest first.
        Built only from stored facts (no model). Thresholds marked [A] are assumptions the owner may change."""
        risks = [f"high: guardrail {f} was raised by the backtest" for f in rep.guardrail_flags
                 if any(h in f for h in HIGH_FLAGS)]
        risks += [f"medium: guardrail {f} was raised by the backtest" for f in rep.guardrail_flags
                  if not any(h in f for h in HIGH_FLAGS)]
        if diff is not None and diff.conflicts:
            risks += [f"high: conflict with an existing rule: {c}" for c in diff.conflicts]
        for c in critic_findings:
            if c.startswith(("high", "critical")):
                risks.append(f"high: critic {c}")
            elif c.startswith("medium"):
                risks.append(f"medium: critic {c}")
        rate = rep.fire_rate
        share = f"{rate * 100:.2f} % of the backtest records ({rep.fires} of {rep.records})"
        if rate > FIRE_RATE_REVIEW:
            risks.append(f"medium: the rule fires on {share}: more than {FIRE_RATE_REVIEW * 100:.0f} % [A], check the "
                         "scope against the clause before approving")
        else:
            risks.append(f"low: the rule fires on {share}, within the expected range")
        try:
            if self.registry.get_snapshot_pin(rep.snapshot_id).synthetic:
                risks.append(f"medium: the backtest ran on SYNTHETIC data ({rep.snapshot_id}): the rates are not "
                             "this bank's real rates")
        except errors.ContractError:
            risks.append(f"medium: snapshot {rep.snapshot_id} has no recorded origin")
        if diff is None:
            risks.append("medium: a new rule (no earlier version), so there is nothing to compare it with")
        try:
            gaps = [m for m in self.registry.get_mappings(lineage.mappings) if m.verdict == "GAP"]
        except errors.ContractError:
            gaps = []
        if gaps:
            risks.append("low: no existing bank policy covers this obligation (policy GAP): the rule is the only check")
        risks.append("medium: obligation criticality is not recorded, so canary and live are treated as critical and "
                     "need 2 distinct approvers")
        order = {"high": 0, "medium": 1, "low": 2}
        return sorted(risks, key=lambda r: order.get(r.split(":", 1)[0], 3))

    @staticmethod
    def risk_tier(pack: ApprovalPack) -> str:
        ranks = {r.split(":", 1)[0] for r in pack.risk_rank}
        if "high" in ranks:
            return "high"
        return "medium" if "medium" in ranks else "low"
