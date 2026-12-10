"""In-memory `Registry` (ICD-1). It enforces the same rules the Postgres implementation must (P1.3):

- obligations must be grounded in a verbatim clause span, all-or-nothing per batch (invariant 2);
- rule versions are immutable: same id+version+hash is idempotent, a different hash is a Conflict (invariant 6);
- results are pinned: an impact report id, and an approval pack id, can never be re-used for different content (5);
- an approval is bound to the exact rule hash and the rule's own case, and the author cannot approve their own rule;
  a deployment needs a live approval for the same hash and case (invariant 4); the lineage query walks clause ->
  deployment (invariant 3);
- labels follow a derived-from graph, so they are correct in ANY insertion order: the label of an artefact is the
  maximum of its own label and the labels of everything it derives from. Labels only go up (5.1);
- every object is re-validated on the way in: models are frozen but their nested dicts are not.
"""
from __future__ import annotations

import copy
from collections.abc import Sequence

from services.contracts import errors
from services.contracts.models import (
    ApprovalPack,
    CaseInfo,
    Decision,
    ImpactReport,
    Lineage,
    Mapping,
    Receipt,
    RuleRef,
    SnapshotPin,
)
from services.contracts.registry_support import assert_int32, assert_plain_json, assert_result_hash, assert_storable
from services.contracts.registry_support import checked as _checked
from services.contracts.registry_support import identity as _identity
from services.contracts.registry_support import key_of as _key
from services.contracts.registry_support import uuid5 as _uuid5
from services.registry.labels import Label
from services.registry.models import Circular, Clause, GroundingError, Obligation, check_grounding
from services.rules.dsl.canonical import rule_hash
from services.rules.dsl.schema import validate_rule


class InMemoryRegistry:
    def __init__(self) -> None:
        self._cases: dict[str, CaseInfo] = {}
        self._pins: dict[str, SnapshotPin] = {}
        self._circulars: dict[str, Circular] = {}
        self._clauses: dict[str, Clause] = {}
        self._obligations: dict[str, Obligation] = {}
        self._mappings: dict[str, Mapping] = {}
        self._mapping_case: dict[str, str] = {}
        self._rules: dict[tuple[str, int], dict] = {}  # (id, version) -> {rule, hash, author, case_id}
        self._impacts: dict[str, ImpactReport] = {}
        self._packs: dict[str, ApprovalPack] = {}
        self._approvals: dict[str, dict] = {}
        self._deployments: dict[str, dict] = {}
        self._own: dict[str, Label] = {}  # artefact id -> its own label (what was stored or set)
        self._parents: dict[str, set[str]] = {}  # artefact id -> ids it derives from (may not exist yet)
        self._seq = 0

    # ---- labels: own label plus the derived-from graph ----
    def _register(self, artifact_id: str, own: Label, parents: Sequence[str] = ()) -> None:
        self._own[artifact_id] = max(own, self._own.get(artifact_id, Label.PUBLIC))
        self._parents.setdefault(artifact_id, set()).update(parents)

    def _link(self, child: str, parent: str) -> None:
        """Record that `child` derives from `parent`. Either side may be stored later; the edge waits for it."""
        self._parents.setdefault(child, set()).add(parent)

    def label_of(self, artifact_id: str) -> Label:
        if artifact_id not in self._own:
            raise errors.NotFound(f"no label for {artifact_id}")
        seen, stack, label = {artifact_id}, [artifact_id], Label.PUBLIC
        while stack:  # iterative with a visited set: a cycle cannot loop forever
            node = stack.pop()
            label = max(label, self._own[node])
            for parent in self._parents.get(node, ()):
                if parent in self._own and parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return label

    def set_label(self, artifact_id: str, label: Label) -> None:
        current = self.label_of(artifact_id)
        if label < current:
            raise errors.PolicyViolation(f"labels never go down: {artifact_id} is {current.name}")
        self._own[artifact_id] = max(self._own[artifact_id], label)

    # ---- cases ----
    def put_case(self, case: CaseInfo) -> str:
        case = _checked(CaseInfo, case)
        if not _identity(case.requested_by) or not _identity(case.author):
            raise errors.SchemaFailure("a case needs a non-blank requester and author")
        existing = self._cases.get(case.id)
        if existing is not None and existing != case:
            raise errors.Conflict(f"case {case.id} already stored with a different requester or author")
        self._cases.setdefault(case.id, case.model_copy(deep=True))
        return case.id

    def get_case(self, case_id: str) -> CaseInfo:
        try:
            return self._cases[case_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"case {case_id}") from None

    def _need_case(self, case_id: str) -> None:
        if case_id not in self._cases:
            raise errors.NotFound(f"case {case_id} does not exist; create it with put_case first")

    # ---- circulars and clauses ----
    def put_circular(self, circular: Circular) -> None:
        circular = _checked(Circular, circular)
        circular = circular.model_copy(update={"clauses": sorted(circular.clauses, key=lambda c: c.id)})  # order by id
        existing = self._circulars.get(circular.id)
        if existing is not None:
            # the label is not compared: it can only have gone up since the first put (reads show the current one)
            if existing.model_copy(update={"label": circular.label}) != circular:
                raise errors.Conflict(f"circular {circular.id} already stored with different content")
            return
        seen: set[str] = set()
        for c in circular.clauses:  # check everything before storing anything
            if c.id in seen or c.id.startswith("clause:"):
                raise errors.SchemaFailure(f"clause id {c.id!r} is repeated or starts with 'clause:'")
            seen.add(c.id)
            assert_int32(c.page, "clause page")
            if c.circular_id != circular.id:
                raise errors.SchemaFailure(f"clause {c.id} says it belongs to {c.circular_id}, not {circular.id}")
            if c.id in self._clauses:  # a clause id is owned by the first circular that stored it
                raise errors.Conflict(f"clause {c.id} is already stored; obligations may be grounded on it")
        self._circulars[circular.id] = circular.model_copy(deep=True)
        self._register(f"circular:{circular.id}", circular.label)
        for c in circular.clauses:
            self._clauses[c.id] = c.model_copy(deep=True)
            self._register(f"clause:{c.id}", Label.PUBLIC, [f"circular:{circular.id}"])

    def get_circular(self, circular_id: str) -> Circular:
        key = _key("circular", circular_id)
        try:
            stored = self._circulars[key]
        except KeyError:
            raise errors.NotFound(f"circular {circular_id}") from None
        return stored.model_copy(deep=True, update={"label": self.label_of(f"circular:{key}")})

    def get_clause(self, clause_id: str) -> Clause:
        try:
            return self._clauses[_key("clause", clause_id)].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"clause {clause_id}") from None

    # ---- obligations ----
    def put_obligations(self, case_id: str, items: Sequence[Obligation]) -> list[str]:
        staged: dict[str, Obligation] = {}
        for raw in items:  # validate everything first: all-or-nothing
            ob = _checked(Obligation, raw)
            assert_int32(ob.deadline_days, "obligation deadline_days")
            assert_plain_json(ob.condition, "obligation condition")
            assert_plain_json(ob.extraction, "obligation extraction")
            clause = self.get_clause(ob.clause_id)
            try:
                check_grounding(ob, clause)
            except GroundingError as e:
                raise errors.GroundingFailure(str(e)) from e
            for known in (self._obligations.get(ob.id), staged.get(ob.id)):
                if known is not None and known.model_copy(update={"label": ob.label}) != ob:  # label: see put_circular
                    raise errors.Conflict(f"obligation {ob.id} already stored with different content")
            staged[ob.id] = ob
        out = []
        for key, ob in staged.items():
            self._obligations[key] = ob.model_copy(deep=True)
            self._register(f"obligation:{key}", ob.label, [f"clause:{ob.clause_id}"])
            out.append(f"obligation:{key}")
        return out

    def get_obligations(self, ids_: Sequence[str]) -> list[Obligation]:
        out = []
        for i in ids_:
            key = _key("obligation", i)
            if key not in self._obligations:
                raise errors.NotFound(f"obligation {i}")
            label = self.label_of(f"obligation:{key}")
            out.append(self._obligations[key].model_copy(deep=True, update={"label": label}))
        return out

    # ---- mappings ----
    def put_mapping(self, case_id: str, mapping: Mapping, label: Label = Label.INTERNAL) -> str:
        mapping = _checked(Mapping, mapping)
        self._need_case(case_id)
        okey = _key("obligation", mapping.obligation_id)
        if okey not in self._obligations:
            raise errors.NotFound(f"obligation {mapping.obligation_id}")
        existing = self._mappings.get(mapping.id)
        if existing is not None and self._mapping_case[mapping.id] != case_id:
            raise errors.Conflict(f"mapping {mapping.id} belongs to another case")
        if existing is not None and existing != mapping:
            raise errors.Conflict(f"mapping {mapping.id} already stored with different content")
        self._mappings[mapping.id] = mapping.model_copy(deep=True)
        self._mapping_case[mapping.id] = case_id
        floor = Label.INTERNAL if mapping.policy_clause_ids else Label.PUBLIC  # policies are internal documents
        self._register(mapping.id, max(label, floor), [f"obligation:{okey}"])
        for rule_artifact in mapping.rule_ids:  # a rule derived from this mapping inherits its label, in any order
            self._link(rule_artifact, mapping.id)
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
        assert_storable(rule, "rule")
        assert_storable(author, "author")
        if not _identity(author):
            raise errors.SchemaFailure("a rule version needs a non-blank author")
        self._need_case(case_id)
        try:
            compiled = validate_rule(rule)
        except (ValueError, TypeError) as e:
            raise errors.SchemaFailure(f"rule failed validation: {type(e).__name__}") from e
        h = rule_hash(compiled)
        key = (compiled.rule.id, compiled.rule.version)
        for (rid, _v), other in self._rules.items():  # a rule id lives in one case (the database enforces it too)
            if rid == key[0] and other["case_id"] != case_id:
                raise errors.Conflict(f"rule {rid} already belongs to case {other['case_id']}")
        existing = self._rules.get(key)
        if existing is not None:
            if existing["hash"] != h:
                raise errors.Conflict(f"rule {key[0]}@{key[1]} is immutable; content differs")
            return RuleRef(rule_id=key[0], version=key[1], rule_hash=h)  # idempotent; stored row is untouched
        for (rid, v), other in self._rules.items():  # the hash ignores version and status: a new version must differ
            if other["hash"] == h:
                raise errors.Conflict(f"identical content is already stored as {rid}@{v}")
        self._rules[key] = {"rule": copy.deepcopy(rule), "hash": h, "author": author, "case_id": case_id}
        okey = _key("obligation", compiled.rule.provenance.obligation)
        # At least INTERNAL; derives from its source obligation even if that is stored later.
        self._register(f"rule:{key[0]}@{key[1]}", Label.INTERNAL, [f"obligation:{okey}"])
        return RuleRef(rule_id=key[0], version=key[1], rule_hash=h)

    def get_rule_version(self, ref: RuleRef) -> dict:
        return copy.deepcopy(self._rule_entry(_checked(RuleRef, ref))["rule"])

    def list_rules(self, *, rule_id: str | None = None, status: str | None = None,
                   queue: str | None = None) -> list[RuleRef]:
        out = []
        for (rid, version), entry in sorted(self._rules.items()):
            body = entry["rule"]
            if rule_id is not None and rid != rule_id:
                continue
            if status is not None and body.get("status") != status:
                continue
            if queue is not None and (body.get("action") or {}).get("queue") != queue:
                continue
            out.append(RuleRef(rule_id=rid, version=version, rule_hash=entry["hash"]))
        return out

    # ---- impact reports ----
    def put_snapshot_pin(self, pin: SnapshotPin) -> str:
        pin = _checked(SnapshotPin, pin)
        if not pin.synthetic and pin.label < Label.RESTRICTED:
            raise errors.PolicyViolation("a snapshot of real data must be pinned as RESTRICTED")
        existing = self._pins.get(pin.snapshot_id)
        if existing is not None and existing != pin:
            raise errors.Conflict(f"{pin.snapshot_id} is already pinned with a different hash, label or synthetic flag")
        self._pins.setdefault(pin.snapshot_id, pin.model_copy(deep=True))
        return pin.snapshot_id

    def get_snapshot_pin(self, snapshot_id: str) -> SnapshotPin:
        assert_storable(snapshot_id, "snapshot id")
        try:
            return self._pins[snapshot_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"no pin for {snapshot_id}") from None

    def put_impact_report(self, report: ImpactReport, case_id: str) -> str:
        report = _checked(ImpactReport, report)
        assert_result_hash(report)
        self._need_case(case_id)
        matches = [k for k, e in self._rules.items() if e["hash"] == report.rule_hash]
        if not matches:
            raise errors.NotFound("no stored rule has the report's rule_hash")
        existing = self._impacts.get(report.id)
        if existing is not None and existing != report:
            raise errors.Conflict(f"impact {report.id} is pinned to a different result")
        for other in self._impacts.values():  # invariant 5: one result per (rule, snapshot, engine, label)
            if (other.id != report.id and (other.rule_hash, other.snapshot_id, other.snapshot_hash,
                                           other.engine_version, other.label) == (
                    report.rule_hash, report.snapshot_id, report.snapshot_hash, report.engine_version, report.label)):
                raise errors.Conflict("a different result is already stored for this rule, snapshot and engine")
        self._impacts[report.id] = report.model_copy(deep=True)
        self._register(report.id, report.label, [f"rule:{k[0]}@{k[1]}" for k in matches])
        for pack_id, pack in self._packs.items():  # a pack for this rule also derives from its later impacts
            if pack.rule.rule_hash == report.rule_hash:
                self._link(pack_id, report.id)
        return report.id

    def get_impact_report(self, impact_id: str) -> ImpactReport:
        try:
            return self._impacts[impact_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"impact {impact_id}") from None

    # ---- approval packs ----
    def put_approval_pack(self, pack: ApprovalPack) -> str:
        pack = _checked(ApprovalPack, pack)
        entry = self._rule_entry(pack.rule)
        if pack.lineage.rule != pack.rule:
            raise errors.Conflict("the pack's lineage is for a different rule than the pack")
        if pack.case_id != entry["case_id"]:
            raise errors.Conflict("the pack's case is not the rule's case")
        for impact_id in pack.lineage.impacts:
            if impact_id not in self._impacts:
                raise errors.NotFound(f"the pack lists {impact_id}, which is not stored")
            if self._impacts[impact_id].rule_hash != pack.rule.rule_hash:
                raise errors.Conflict(f"{impact_id} is an impact report for a different rule")
        existing = self._packs.get(pack.id)
        if existing is not None and existing != pack:
            raise errors.Conflict(f"pack {pack.id} is what the approver reviews; it cannot be replaced")
        self._packs[pack.id] = pack.model_copy(deep=True)
        parents = [f"rule:{pack.rule.rule_id}@{pack.rule.version}", *pack.lineage.impacts]
        parents += [i for i, r in self._impacts.items() if r.rule_hash == pack.rule.rule_hash]
        self._register(pack.id, pack.label, parents)
        return pack.id

    def get_approval_pack(self, pack_id: str) -> ApprovalPack:
        try:
            return self._packs[pack_id].model_copy(deep=True)
        except KeyError:
            raise errors.NotFound(f"pack {pack_id}") from None

    # ---- approvals and deployments ----
    def record_approval(self, case_id: str, ref: RuleRef, decision: Decision) -> str:
        ref, decision = _checked(RuleRef, ref), _checked(Decision, decision)
        entry = self._rule_entry(ref)
        if entry["case_id"] != case_id:
            raise errors.Conflict("the rule belongs to a different case")
        if decision.rule_hash != ref.rule_hash:
            raise errors.Conflict("the decision was made on a different rule hash")
        if decision.decision == "approve" and _identity(decision.approver) == _identity(entry["author"]):
            # Author only: the requester is unknown here. The requester check lives in the workflow and OPA (P7.1),
            # which should compare stable subject ids, not display names.
            raise errors.PolicyViolation("the author of a rule cannot approve it")
        aid = "approval:" + _uuid5(case_id, f"{ref.rule_id}@{ref.version}", ref.rule_hash, decision.approver,
                                   decision.decision)
        known = self._approvals.get(aid)
        if known is not None and known["decision"].comment != decision.comment:
            raise errors.Conflict("this decision was already recorded with a different comment")
        self._seq += 1  # re-recording moves a decision to the front, so it counts as the latest
        self._approvals[aid] = {"case_id": case_id, "ref": ref, "decision": decision.model_copy(deep=True),
                                "seq": self._seq}
        self._register(aid, Label.INTERNAL, [f"rule:{ref.rule_id}@{ref.version}"])
        return aid

    def record_deployment(self, case_id: str, receipt: Receipt, approval_id: str) -> str:
        receipt = _checked(Receipt, receipt)
        approval = self._approvals.get(approval_id)
        if approval is None:
            raise errors.NotFound(f"approval {approval_id}")
        if approval["case_id"] != case_id:
            raise errors.ApprovalInvalid("the approval belongs to a different case")
        if approval["decision"].decision != "approve":
            raise errors.ApprovalInvalid("the approval is not an approve decision")
        if receipt.rule_hash != approval["ref"].rule_hash:
            raise errors.ApprovalInvalid("the receipt is for a different rule hash than the approval")
        if receipt.status not in ("PUBLISHED", "ACTIVE"):
            raise errors.ApprovalInvalid(f"a {receipt.status} receipt is not a deployment")
        newer = [a for a in self._approvals.values()
                 if a["case_id"] == case_id and a["ref"] == approval["ref"] and a["seq"] > approval["seq"]]
        if any(a["decision"].decision != "approve" for a in newer):
            raise errors.ApprovalInvalid("a later decision on this rule overrides the approval")
        did = "deployment:" + _uuid5(case_id, approval_id, receipt.engine, receipt.artifact_id)
        known = self._deployments.get(did)
        if known is not None:
            if known["receipt"].status != receipt.status:
                raise errors.Conflict(f"{did} is already recorded with different facts (for example a status)")
            return did
        self._deployments[did] = {"case_id": case_id, "approval_id": approval_id, "receipt": receipt}
        self._register(did, Label.INTERNAL, [approval_id])
        return did

    # ---- lineage ----
    def lineage(self, ref: RuleRef) -> Lineage:
        ref = _checked(RuleRef, ref)
        entry = self._rule_entry(ref)
        rule_artifact = f"rule:{ref.rule_id}@{ref.version}"
        prov = entry["rule"].get("provenance", {})
        okey = _key("obligation", prov.get("obligation", ""))
        obligations = [f"obligation:{okey}"] if okey in self._obligations else []
        clauses = [f"clause:{self._obligations[okey].clause_id}"] if obligations else []
        mappings = sorted((m for m in self._mappings.values() if rule_artifact in m.rule_ids), key=lambda m: m.id)
        policy_ids = list(dict.fromkeys(p for m in mappings for p in m.policy_clause_ids))
        impacts = sorted(i for i, r in self._impacts.items() if r.rule_hash == ref.rule_hash)
        approvals = sorted(a for a, v in self._approvals.items() if v["ref"] == ref)
        deployments = sorted(d for d, v in self._deployments.items() if v["approval_id"] in approvals)
        return Lineage(rule=ref, clauses=clauses, obligations=obligations, policy_clause_ids=policy_ids,
                       mappings=[m.id for m in mappings], impacts=impacts, approvals=approvals,
                       deployments=deployments)
