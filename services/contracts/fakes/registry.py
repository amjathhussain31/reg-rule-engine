"""In-memory `Registry` (ICD-1). It enforces the same rules the Postgres implementation must (P1.3):

- obligations must be grounded in a verbatim clause span, all-or-nothing per batch (invariant 2);
- rule versions are immutable: same id+version+hash is idempotent, a different hash is a Conflict (invariant 6);
- results are pinned: an impact report id can never be re-used for a different result (invariant 5);
- an approval is bound to the exact rule hash and the author cannot approve their own rule (invariant 4);
- a deployment needs an approval for the same hash; the lineage query walks clause -> deployment (invariant 3);
- labels only go up, and derived artefacts inherit the maximum of their inputs.
"""
from __future__ import annotations

import copy
import uuid
from collections.abc import Sequence

from services.contracts import errors
from services.contracts.models import (
    ApprovalPack,
    Decision,
    ImpactReport,
    Lineage,
    Mapping,
    Receipt,
    RuleRef,
)
from services.registry.labels import Label
from services.registry.models import Circular, Clause, GroundingError, Obligation, check_grounding
from services.rules.dsl.canonical import rule_hash
from services.rules.dsl.schema import validate_rule


def _key(kind: str, value: str) -> str:
    """Accept both `OBL-1` and `obligation:OBL-1`."""
    prefix = kind + ":"
    return value[len(prefix):] if value.startswith(prefix) else value


def _uuid5(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "|".join(parts)))


class InMemoryRegistry:
    def __init__(self) -> None:
        self._circulars: dict[str, Circular] = {}
        self._clauses: dict[str, Clause] = {}
        self._obligations: dict[str, Obligation] = {}
        self._mappings: dict[str, Mapping] = {}
        self._rules: dict[tuple[str, int], dict] = {}  # (id, version) -> {rule, hash, author, case_id}
        self._impacts: dict[str, ImpactReport] = {}
        self._packs: dict[str, ApprovalPack] = {}
        self._approvals: dict[str, dict] = {}
        self._deployments: dict[str, dict] = {}
        self._labels: dict[str, Label] = {}

    # ---- labels ----
    def _raise_label(self, artifact_id: str, label: Label) -> None:
        self._labels[artifact_id] = max(label, self._labels.get(artifact_id, Label.PUBLIC))

    def label_of(self, artifact_id: str) -> Label:
        try:
            return self._labels[artifact_id]
        except KeyError:
            raise errors.NotFound(f"no label for {artifact_id}") from None

    def set_label(self, artifact_id: str, label: Label) -> None:
        current = self.label_of(artifact_id)
        if label < current:
            raise errors.PolicyViolation(f"labels never go down: {artifact_id} is {current.name}")
        self._labels[artifact_id] = label

    # ---- circulars and clauses ----
    def put_circular(self, circular: Circular) -> None:
        existing = self._circulars.get(circular.id)
        if existing is not None:
            if existing != circular:
                raise errors.Conflict(f"circular {circular.id} already stored with different content")
            return
        self._circulars[circular.id] = circular.model_copy(deep=True)
        self._raise_label(f"circular:{circular.id}", circular.label)
        for c in circular.clauses:
            self._clauses[c.id] = c.model_copy(deep=True)
            self._raise_label(f"clause:{c.id}", circular.label)

    def get_circular(self, circular_id: str) -> Circular:
        try:
            return self._circulars[_key("circular", circular_id)].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"circular {circular_id}") from None

    def get_clause(self, clause_id: str) -> Clause:
        try:
            return self._clauses[_key("clause", clause_id)].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"clause {clause_id}") from None

    # ---- obligations ----
    def put_obligations(self, case_id: str, items: Sequence[Obligation]) -> list[str]:
        staged: dict[str, Obligation] = {}
        for ob in items:  # validate everything first: all-or-nothing
            clause = self.get_clause(ob.clause_id)
            try:
                check_grounding(ob, clause)
            except GroundingError as e:
                raise errors.GroundingFailure(str(e)) from e
            for known in (self._obligations.get(ob.id), staged.get(ob.id)):
                if known is not None and known != ob:
                    raise errors.Conflict(f"obligation {ob.id} already stored with different content")
            staged[ob.id] = ob
        out = []
        for key, ob in staged.items():
            self._obligations[key] = ob.model_copy(deep=True)
            self._raise_label(f"obligation:{key}", max(ob.label, self.label_of(f"clause:{ob.clause_id}")))
            out.append(f"obligation:{key}")
        return out

    def get_obligations(self, ids_: Sequence[str]) -> list[Obligation]:
        out = []
        for i in ids_:
            try:
                out.append(self._obligations[_key("obligation", i)].model_copy(deep=True))
            except KeyError:
                raise errors.NotFound(f"obligation {i}") from None
        return out

    # ---- mappings ----
    def put_mapping(self, case_id: str, mapping: Mapping, label: Label = Label.INTERNAL) -> str:
        okey = _key("obligation", mapping.obligation_id)
        if okey not in self._obligations:
            raise errors.NotFound(f"obligation {mapping.obligation_id}")
        existing = self._mappings.get(mapping.id)
        if existing is not None and existing != mapping:
            raise errors.Conflict(f"mapping {mapping.id} already stored with different content")
        self._mappings[mapping.id] = mapping.model_copy(deep=True)
        self._raise_label(mapping.id, max(label, self.label_of(f"obligation:{okey}")))
        return mapping.id

    def get_mappings(self, ids_: Sequence[str]) -> list[Mapping]:
        out = []
        for i in ids_:
            try:
                out.append(self._mappings[i].model_copy(deep=True))
            except KeyError:
                raise errors.NotFound(f"mapping {i}") from None
        return out

    # ---- rules ----
    def _rule_entry(self, ref: RuleRef) -> dict:
        entry = self._rules.get((ref.rule_id, ref.version))
        if entry is None:
            raise errors.NotFound(f"rule {ref.rule_id}@{ref.version}")
        if entry["hash"] != ref.rule_hash:
            raise errors.Conflict(f"rule {ref.rule_id}@{ref.version} has a different hash than the reference")
        return entry

    def put_rule_version(self, rule: dict, case_id: str, author: str) -> RuleRef:
        try:
            compiled = validate_rule(rule)
        except (ValueError, TypeError) as e:
            raise errors.SchemaFailure(f"rule failed validation: {type(e).__name__}") from e
        h = rule_hash(compiled)
        key = (compiled.rule.id, compiled.rule.version)
        existing = self._rules.get(key)
        if existing is not None:
            if existing["hash"] != h:
                raise errors.Conflict(f"rule {key[0]}@{key[1]} is immutable; content differs")
            return RuleRef(rule_id=key[0], version=key[1], rule_hash=h)  # idempotent; stored row is untouched
        self._rules[key] = {"rule": copy.deepcopy(rule), "hash": h, "author": author, "case_id": case_id}
        self._raise_label(f"rule:{key[0]}@{key[1]}", Label.INTERNAL)
        return RuleRef(rule_id=key[0], version=key[1], rule_hash=h)

    def get_rule_version(self, ref: RuleRef) -> dict:
        return copy.deepcopy(self._rule_entry(ref)["rule"])

    # ---- impact reports ----
    def put_impact_report(self, report: ImpactReport, case_id: str) -> str:
        matches = [k for k, e in self._rules.items() if e["hash"] == report.rule_hash]
        if not matches:
            raise errors.NotFound("no stored rule has the report's rule_hash")
        existing = self._impacts.get(report.id)
        if existing is not None and existing != report:
            raise errors.Conflict(f"impact {report.id} is pinned to a different result")
        self._impacts[report.id] = report.model_copy(deep=True)
        floor = max(self._labels[f"rule:{k[0]}@{k[1]}"] for k in matches)
        self._raise_label(report.id, max(report.label, floor))
        return report.id

    def get_impact_report(self, impact_id: str) -> ImpactReport:
        try:
            return self._impacts[impact_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"impact {impact_id}") from None

    # ---- approval packs ----
    def put_approval_pack(self, pack: ApprovalPack) -> str:
        self._rule_entry(pack.rule)
        self._packs[pack.id] = pack.model_copy(deep=True)
        self._raise_label(pack.id, pack.label)
        return pack.id

    def get_approval_pack(self, pack_id: str) -> ApprovalPack:
        try:
            return self._packs[pack_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"pack {pack_id}") from None

    # ---- approvals and deployments ----
    def record_approval(self, case_id: str, ref: RuleRef, decision: Decision) -> str:
        entry = self._rule_entry(ref)
        if decision.rule_hash != ref.rule_hash:
            raise errors.Conflict("the decision was made on a different rule hash")
        if decision.decision == "approve" and decision.approver == entry["author"]:
            raise errors.PolicyViolation("the author of a rule cannot approve it")
        aid = "approval:" + _uuid5(case_id, f"{ref.rule_id}@{ref.version}", ref.rule_hash, decision.approver,
                                   decision.decision)
        self._approvals[aid] = {"case_id": case_id, "ref": ref, "decision": decision.model_copy(deep=True)}
        self._raise_label(aid, Label.INTERNAL)
        return aid

    def record_deployment(self, case_id: str, receipt: Receipt, approval_id: str) -> str:
        approval = self._approvals.get(approval_id)
        if approval is None:
            raise errors.NotFound(f"approval {approval_id}")
        if approval["decision"].decision != "approve":
            raise errors.ApprovalInvalid("the approval is not an approve decision")
        if receipt.rule_hash != approval["ref"].rule_hash:
            raise errors.ApprovalInvalid("the receipt is for a different rule hash than the approval")
        did = "deployment:" + _uuid5(case_id, approval_id, receipt.engine, receipt.artifact_id)
        self._deployments[did] = {"case_id": case_id, "approval_id": approval_id, "receipt": receipt}
        self._raise_label(did, Label.INTERNAL)
        return did

    # ---- lineage ----
    def lineage(self, ref: RuleRef) -> Lineage:
        entry = self._rule_entry(ref)
        rule_artifact = f"rule:{ref.rule_id}@{ref.version}"
        prov = entry["rule"].get("provenance", {})
        okey = _key("obligation", prov.get("obligation", ""))
        obligations = [f"obligation:{okey}"] if okey in self._obligations else []
        clauses = [f"clause:{self._obligations[okey].clause_id}"] if obligations else []
        mappings = [m for m in self._mappings.values() if rule_artifact in m.rule_ids]
        policy_ids = list(dict.fromkeys(p for m in mappings for p in m.policy_clause_ids))
        impacts = [i for i, r in self._impacts.items() if r.rule_hash == ref.rule_hash]
        approvals = [a for a, v in self._approvals.items() if v["ref"] == ref]
        deployments = [d for d, v in self._deployments.items() if v["approval_id"] in approvals]
        return Lineage(rule=ref, clauses=clauses, obligations=obligations, policy_clause_ids=policy_ids,
                       mappings=[m.id for m in mappings], impacts=impacts, approvals=approvals,
                       deployments=deployments)

