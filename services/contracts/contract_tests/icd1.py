"""ICD-1 contract suite for `Registry`. Subclass it in a `Test*` class and provide a `registry` fixture that
returns a fresh, empty registry (see tests/contracts/conftest.py). Every implementation must pass all of it."""
from __future__ import annotations

import copy
from datetime import UTC, datetime

import pytest

from services.contracts import errors, ids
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
from services.contracts.protocols import Registry
from services.registry.labels import Label
from services.registry.models import Circular, Clause, Obligation, span_hash
from services.rules.dsl.canonical import rule_hash

CLAUSE_TEXT = ("Reporting entities shall report all cash deposits\n of INR 1,000,000 or more\n"
               "made by a customer in a day within 15 days.")
SPAN = "shall report all cash deposits of INR 1,000,000 or more"
CIRCULAR_ID = "CIR-2027-03"
CLAUSE_ID = "CIR-2027-03/4.2(b)"
H = "sha256:" + "a" * 64
U1 = "123e4567-e89b-42d3-a456-426614174001"
U2 = "123e4567-e89b-42d3-a456-426614174002"
U3 = "123e4567-e89b-42d3-a456-426614174003"
NOW = datetime(2027, 3, 1, 10, tzinfo=UTC)

RULE = {
    "dsl_version": "1.0", "id": "AML-CTR-001", "version": 3, "status": "draft",
    "scope": {"segments": ["retail"], "channels": ["branch"], "currency": "INR", "timezone": "Asia/Kolkata"},
    "when": "txn.type == 'cash_deposit'",
    "aggregate": {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                  "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"},
    "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"},
    "effective": {"from": "2027-01-01"},
    "rationale": "Cash deposits per customer over 24 hours at or above the threshold require reporting.",
    "provenance": {"circular": CIRCULAR_ID, "clause": "4.2(b)", "obligation": "OBL-0142", "span_hash": "sha256:abc"},
}


def make_circular(label: Label = Label.PUBLIC) -> Circular:
    clause = Clause(id=CLAUSE_ID, circular_id=CIRCULAR_ID, path=["4", "4.2", "(b)"], text=CLAUSE_TEXT)
    return Circular(id=CIRCULAR_ID, content_hash=H, title="Cash reporting", label=label, clauses=[clause])


def make_obligation(**kw) -> Obligation:
    base = dict(id="OBL-0142", clause_id=CLAUSE_ID, modality="MUST", actor="reporting_entity",
                action="report_cash_transactions", span_text=SPAN, span_hash=span_hash(SPAN),
                threshold={"op": ">=", "value": "1000000", "unit": "INR"})
    base.update(kw)
    return Obligation(**base)


def make_rule(**kw) -> dict:
    rule = copy.deepcopy(RULE)
    rule.update(kw)
    return rule


def make_mapping(rule_artifact: str = "rule:AML-CTR-001@3", **kw) -> Mapping:
    base = dict(id=f"mapping:{U1}", obligation_id="obligation:OBL-0142", verdict="PARTIAL",
                policy_clause_ids=["POL-AML-7/2"], policy_hashes=[H], rule_ids=[rule_artifact],
                explanation="policy covers part", required_fields=["txn.amount"], backtestable=True)
    base.update(kw)
    return Mapping.model_validate(base)


def make_impact(rule_hash_value: str, impact_id: str = f"impact:{U2}", **kw) -> ImpactReport:
    base = dict(id=impact_id, rule_hash=rule_hash_value, snapshot_id="snapshot:s1", snapshot_hash=H,
                engine_version="ref-1.0", records=1000, fires=25, fire_rate="0.025", result_hash=H,
                label="INTERNAL")
    base.update(kw)
    if "result_hash" not in kw:  # a genuine report: its hash is the hash of its content (invariant 5)
        from services.rules.backtest import result_hash_of
        base["result_hash"] = result_hash_of(ImpactReport.model_validate(base))
    return ImpactReport.model_validate(base)


class Icd1Suite:
    """All tests take the `registry` fixture."""

    @pytest.fixture(autouse=True)
    def _the_default_case(self, registry):
        registry.put_case(CaseInfo(id="case-1", requested_by="requester", author="agent"))

    # -- helpers --
    def seed(self, registry: Registry, author: str = "agent") -> RuleRef:
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        return registry.put_rule_version(make_rule(), "case-1", author)

    # -- circulars and clauses --
    def test_circular_and_clause_round_trip(self, registry):
        registry.put_circular(make_circular())
        assert registry.get_circular(CIRCULAR_ID).title == "Cash reporting"
        assert registry.get_clause(CLAUSE_ID).text == CLAUSE_TEXT
        assert registry.get_clause(f"clause:{CLAUSE_ID}").id == CLAUSE_ID  # artefact-id form works too

    def test_missing_things_raise_not_found(self, registry):
        for call in (lambda: registry.get_circular("CIR-NOPE"), lambda: registry.get_clause("CIR-NOPE/1"),
                     lambda: registry.get_obligations(["OBL-NOPE"]), lambda: registry.get_mappings([f"mapping:{U3}"]),
                     lambda: registry.get_impact_report(f"impact:{U3}"), lambda: registry.label_of("snapshot:nope")):
            with pytest.raises(errors.NotFound):
                call()

    # -- obligations: invariant 2 --
    def test_grounded_obligations_are_stored_and_returned(self, registry):
        registry.put_circular(make_circular())
        out = registry.put_obligations("case-1", [make_obligation()])
        assert out == ["obligation:OBL-0142"]
        assert registry.get_obligations(out)[0].span_text == SPAN

    def test_ungrounded_obligation_is_rejected_and_the_whole_batch_is_not_stored(self, registry):
        registry.put_circular(make_circular())
        bad_span = "shall report all cash deposits of INR 9,999,999 or more"
        bad = make_obligation(id="OBL-0143", span_text=bad_span, span_hash=span_hash(bad_span), threshold=None)
        with pytest.raises(errors.GroundingFailure):
            registry.put_obligations("case-1", [make_obligation(), bad])
        with pytest.raises(errors.NotFound):  # nothing from the failed batch was kept
            registry.get_obligations(["OBL-0142"])

    def test_obligation_for_an_unknown_clause_is_not_found(self, registry):
        registry.put_circular(make_circular())
        with pytest.raises(errors.NotFound):
            registry.put_obligations("case-1", [make_obligation(clause_id="CIR-2027-03/9.9")])

    def test_conflicting_obligation_with_the_same_id_is_rejected(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.put_obligations("case-1", [make_obligation()])  # identical: idempotent
        other = "shall report all cash deposits of INR 1,000,000"
        with pytest.raises(errors.Conflict):
            registry.put_obligations("case-1", [make_obligation(span_text=other, span_hash=span_hash(other))])

    # -- rule versions: immutable (invariant 6) --
    def test_put_rule_version_returns_a_ref_bound_to_the_rule_hash(self, registry):
        ref = registry.put_rule_version(make_rule(), "case-1", "agent")
        assert ref == RuleRef(rule_id="AML-CTR-001", version=3, rule_hash=rule_hash(make_rule()))
        assert registry.get_rule_version(ref)["id"] == "AML-CTR-001"

    def test_same_content_is_idempotent_even_if_only_status_changes(self, registry):
        a = registry.put_rule_version(make_rule(), "case-1", "agent")
        b = registry.put_rule_version(make_rule(), "case-1", "agent")
        c = registry.put_rule_version(make_rule(status="approved"), "case-1", "agent")  # status is not hashed
        assert a == b == c
        assert registry.get_rule_version(a)["status"] == "draft"  # the stored version never changed

    def test_changed_content_under_the_same_version_is_a_conflict(self, registry):
        registry.put_rule_version(make_rule(), "case-1", "agent")
        changed = make_rule(when="txn.type == 'cash_withdrawal'")
        with pytest.raises(errors.Conflict):
            registry.put_rule_version(changed, "case-1", "agent")

    def test_a_new_version_is_a_new_immutable_row(self, registry):
        v3 = registry.put_rule_version(make_rule(), "case-1", "agent")
        v4 = registry.put_rule_version(make_rule(version=4, when="txn.type == 'cash_withdrawal'"), "case-1", "agent")
        assert v4.version == 4 and v4.rule_hash != v3.rule_hash
        assert registry.get_rule_version(v3)["when"] == "txn.type == 'cash_deposit'"

    def test_invalid_rule_is_a_schema_failure(self, registry):
        with pytest.raises(errors.SchemaFailure):
            registry.put_rule_version(make_rule(when="this is not ((valid"), "case-1", "agent")
        with pytest.raises(errors.SchemaFailure):
            registry.put_rule_version({"id": "x"}, "case-1", "agent")

    def test_returned_rules_are_copies(self, registry):
        ref = registry.put_rule_version(make_rule(), "case-1", "agent")
        got = registry.get_rule_version(ref)
        got["when"] = "tampered"
        assert registry.get_rule_version(ref)["when"] == "txn.type == 'cash_deposit'"

    def test_get_rule_version_unknown_and_wrong_hash(self, registry):
        ref = registry.put_rule_version(make_rule(), "case-1", "agent")
        with pytest.raises(errors.NotFound):
            registry.get_rule_version(RuleRef(rule_id="AML-CTR-001", version=9, rule_hash=ref.rule_hash))
        with pytest.raises(errors.Conflict):
            registry.get_rule_version(RuleRef(rule_id="AML-CTR-001", version=3, rule_hash=H))

    # -- mappings and labels --
    def test_mapping_needs_an_existing_obligation(self, registry):
        with pytest.raises(errors.NotFound):
            registry.put_mapping("case-1", make_mapping())

    def test_mapping_round_trip_and_label_inherits_the_maximum(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation(label=Label.INTERNAL)])
        mid = registry.put_mapping("case-1", make_mapping(), label=Label.PUBLIC)
        assert registry.get_mappings([mid])[0].verdict == "PARTIAL"
        assert registry.label_of(mid) == Label.INTERNAL  # max(PUBLIC, obligation INTERNAL)

    def test_labels_circular_public_derived_internal(self, registry):
        ref = self.seed(registry)
        assert registry.label_of(f"circular:{CIRCULAR_ID}") == Label.PUBLIC
        assert registry.label_of("rule:AML-CTR-001@3") == Label.INTERNAL
        assert ref.rule_id == "AML-CTR-001"

    def test_impact_label_never_drops_below_its_rule(self, registry):
        ref = self.seed(registry)
        rep = make_impact(ref.rule_hash, label="PUBLIC")
        registry.put_impact_report(rep, "case-1")
        assert registry.label_of(rep.id) >= registry.label_of("rule:AML-CTR-001@3")

    def test_labels_can_be_raised_but_never_lowered(self, registry):
        registry.put_circular(make_circular())
        registry.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
        assert registry.label_of(f"circular:{CIRCULAR_ID}") == Label.RESTRICTED
        with pytest.raises(errors.PolicyViolation):
            registry.set_label(f"circular:{CIRCULAR_ID}", Label.PUBLIC)

    # -- impact reports: invariant 5 --
    def test_impact_report_needs_its_rule_and_is_pinned(self, registry):
        with pytest.raises(errors.NotFound):
            registry.put_impact_report(make_impact(H), "case-1")
        ref = self.seed(registry)
        rep = make_impact(ref.rule_hash)
        assert registry.put_impact_report(rep, "case-1") == rep.id
        assert registry.put_impact_report(rep, "case-1") == rep.id  # idempotent
        assert registry.get_impact_report(rep.id) == rep
        with pytest.raises(errors.Conflict):  # same id, different result: results are pinned
            registry.put_impact_report(make_impact(ref.rule_hash, fires=26), "case-1")

    # -- approval pack --
    def test_approval_pack_round_trip_needs_its_rule(self, registry):
        ref = self.seed(registry)
        pack = ApprovalPack.model_validate({
            "id": f"pack:{U3}", "case_id": "case-1", "rule": ref.model_dump(),
            "lineage": Lineage(rule=ref).model_dump(), "label": "INTERNAL"})
        assert registry.put_approval_pack(pack) == pack.id
        assert registry.get_approval_pack(pack.id) == pack
        ghost = pack.model_copy(update={"id": f"pack:{U1}", "rule": RuleRef(rule_id="X-1", version=1, rule_hash=H)})
        with pytest.raises(errors.NotFound):
            registry.put_approval_pack(ghost)

    # -- approvals and deployments: invariants 3 and 4 --
    def decision(self, ref: RuleRef, approver: str = "checker", decision: str = "approve", **kw) -> Decision:
        return Decision(approver=approver, decision=decision, rule_hash=kw.get("rule_hash", ref.rule_hash),
                        comment=kw.get("comment", ""))

    def test_approval_must_be_for_the_exact_rule_hash(self, registry):
        ref = self.seed(registry)
        with pytest.raises(errors.Conflict):
            registry.record_approval("case-1", ref, self.decision(ref, rule_hash=H))

    def test_the_author_cannot_approve_their_own_rule(self, registry):
        ref = self.seed(registry, author="agent")
        with pytest.raises(errors.PolicyViolation):
            registry.record_approval("case-1", ref, self.decision(ref, approver="agent"))
        registry.record_approval("case-1", ref, self.decision(ref, approver="agent", decision="reject"))  # allowed

    def test_approval_is_idempotent_and_returns_an_approval_id(self, registry):
        ref = self.seed(registry)
        a = registry.record_approval("case-1", ref, self.decision(ref))
        b = registry.record_approval("case-1", ref, self.decision(ref))
        assert a == b and ids.parse_id(a, kind="approval")

    def test_deployment_needs_an_approve_for_the_same_hash(self, registry):
        ref = self.seed(registry)
        receipt = Receipt(engine="sandbox", artifact_id="art-1", rule_hash=ref.rule_hash, published_at=NOW,
                          status="PUBLISHED")
        with pytest.raises(errors.NotFound):
            registry.record_deployment("case-1", receipt, f"approval:{U3}")
        rejected = registry.record_approval("case-1", ref, self.decision(ref, decision="reject"))
        with pytest.raises(errors.ApprovalInvalid):
            registry.record_deployment("case-1", receipt, rejected)
        approved = registry.record_approval("case-1", ref, self.decision(ref))
        wrong = receipt.model_copy(update={"rule_hash": H})
        with pytest.raises(errors.ApprovalInvalid):
            registry.record_deployment("case-1", wrong, approved)
        did = registry.record_deployment("case-1", receipt, approved)
        assert ids.parse_id(did, kind="deployment")

    # -- review fixes: packs are immutable, labels flow upward, approvals are case- and order-aware --
    def make_pack(self, ref: RuleRef, label: str = "PUBLIC", impacts: tuple[str, ...] = (), **kw) -> ApprovalPack:
        lineage = Lineage(rule=ref, impacts=list(impacts))
        data = {"id": f"pack:{U3}", "case_id": "case-1", "rule": ref.model_dump(), "lineage": lineage.model_dump(),
                "label": label}
        data.update(kw)
        return ApprovalPack.model_validate(data)

    def test_an_approval_pack_cannot_be_replaced_under_the_same_id(self, registry):
        ref = self.seed(registry)
        pack = self.make_pack(ref)
        registry.put_approval_pack(pack)
        registry.put_approval_pack(pack)  # identical: idempotent
        with pytest.raises(errors.Conflict):
            registry.put_approval_pack(self.make_pack(ref, critic_findings=["swapped"]))
        assert registry.get_approval_pack(pack.id).critic_findings == []

    def test_a_pack_label_is_floored_by_its_rule_and_impacts(self, registry):
        ref = self.seed(registry)
        assert registry.label_of(registry.put_approval_pack(self.make_pack(ref, label="PUBLIC"))) >= Label.INTERNAL
        rep = make_impact(ref.rule_hash, label="RESTRICTED")
        registry.put_impact_report(rep, "case-1")
        pid = registry.put_approval_pack(self.make_pack(ref, label="PUBLIC", impacts=(rep.id,), id=f"pack:{U1}"))
        assert registry.label_of(pid) == Label.RESTRICTED

    def test_a_rule_inherits_the_label_of_its_source_obligation(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation(label=Label.RESTRICTED)])
        registry.put_rule_version(make_rule(), "case-1", "agent")
        assert registry.label_of("rule:AML-CTR-001@3") == Label.RESTRICTED

    def test_a_mapping_stored_later_raises_the_label_of_the_rule_it_lists(self, registry):
        self.seed(registry)
        registry.put_mapping("case-1", make_mapping(), label=Label.RESTRICTED)
        assert registry.label_of("rule:AML-CTR-001@3") == Label.RESTRICTED

    def test_a_mapping_that_cites_policies_is_at_least_internal(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])  # PUBLIC obligation
        mid = registry.put_mapping("case-1", make_mapping(), label=Label.PUBLIC)
        assert registry.label_of(mid) == Label.INTERNAL

    def test_self_approval_check_ignores_case_and_whitespace(self, registry):
        ref = self.seed(registry, author="agent")
        with pytest.raises(errors.PolicyViolation):
            registry.record_approval("case-1", ref, self.decision(ref, approver="  Agent "))

    def receipt(self, ref: RuleRef, status: str = "PUBLISHED", engine: str = "sandbox",
                artifact_id: str = "art-1") -> Receipt:
        return Receipt(engine=engine, artifact_id=artifact_id, rule_hash=ref.rule_hash, published_at=NOW,
                       status=status)

    def test_deployment_needs_a_published_receipt(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        for bad in ("UNSUPPORTED", "FAILED", "INACTIVE"):
            with pytest.raises(errors.ApprovalInvalid):
                registry.record_deployment("case-1", self.receipt(ref, bad), aid)
        registry.record_deployment("case-1", self.receipt(ref, "ACTIVE"), aid)

    def test_an_approval_cannot_authorise_a_deployment_in_another_case(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        with pytest.raises(errors.ApprovalInvalid):
            registry.record_deployment("other-case", self.receipt(ref), aid)

    def test_a_later_reject_voids_an_earlier_approve_until_it_is_approved_again(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref, approver="checker"))
        registry.record_approval("case-1", ref, self.decision(ref, approver="checker2", decision="reject"))
        with pytest.raises(errors.ApprovalInvalid):
            registry.record_deployment("case-1", self.receipt(ref), aid)
        assert registry.record_approval("case-1", ref, self.decision(ref, approver="checker")) == aid  # re-approve
        registry.record_deployment("case-1", self.receipt(ref), aid)

    # -- review 2: labels follow the derived-from graph in ANY order (restricted data must never be under-labelled) --
    def test_a_mapping_raised_later_cascades_to_impact_and_pack(self, registry):
        ref = self.seed(registry)
        rep = make_impact(ref.rule_hash)
        registry.put_impact_report(rep, "case-1")
        pid = registry.put_approval_pack(self.make_pack(ref, impacts=(rep.id,)))
        registry.put_mapping("case-1", make_mapping(), label=Label.RESTRICTED)
        assert registry.label_of("rule:AML-CTR-001@3") == Label.RESTRICTED
        assert registry.label_of(rep.id) == Label.RESTRICTED
        assert registry.label_of(pid) == Label.RESTRICTED

    def test_raising_a_circular_cascades_to_clause_obligation_rule_and_beyond(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        did = registry.record_deployment("case-1", self.receipt(ref), aid)
        registry.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
        for artifact in (f"clause:{CLAUSE_ID}", "obligation:OBL-0142", "rule:AML-CTR-001@3", aid, did):
            assert registry.label_of(artifact) == Label.RESTRICTED, artifact

    def test_a_rule_stored_before_its_restricted_obligation_still_inherits_it(self, registry):
        registry.put_circular(make_circular())
        registry.put_rule_version(make_rule(), "case-1", "agent")  # the obligation does not exist yet
        assert registry.label_of("rule:AML-CTR-001@3") == Label.INTERNAL
        registry.put_obligations("case-1", [make_obligation(label=Label.RESTRICTED)])
        assert registry.label_of("rule:AML-CTR-001@3") == Label.RESTRICTED

    def test_raising_an_obligation_after_the_rule_exists_cascades(self, registry):
        self.seed(registry)
        registry.set_label("obligation:OBL-0142", Label.RESTRICTED)
        assert registry.label_of("rule:AML-CTR-001@3") == Label.RESTRICTED

    def test_a_pack_cannot_list_an_impact_that_does_not_exist(self, registry):
        ref = self.seed(registry)
        with pytest.raises(errors.NotFound):
            registry.put_approval_pack(self.make_pack(ref, impacts=(f"impact:{U1}",)))

    def test_an_impact_stored_after_the_pack_still_raises_the_pack(self, registry):
        ref = self.seed(registry)
        pid = registry.put_approval_pack(self.make_pack(ref))
        registry.put_impact_report(make_impact(ref.rule_hash, label="RESTRICTED"), "case-1")
        assert registry.label_of(pid) == Label.RESTRICTED

    def test_set_label_cannot_lower_below_an_inherited_label(self, registry):
        self.seed(registry)
        registry.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
        with pytest.raises(errors.PolicyViolation):
            registry.set_label("rule:AML-CTR-001@3", Label.INTERNAL)

    # -- review 2: stored objects are re-validated (frozen models still hold mutable nested dicts) --
    def test_tampered_objects_are_refused_as_schema_failures(self, registry):
        ref = self.seed(registry)
        pack = self.make_pack(ref)
        pack.impact_summary["amount"] = 1.5  # nested dict edited after validation
        with pytest.raises(errors.SchemaFailure):
            registry.put_approval_pack(pack)
        with pytest.raises(errors.SchemaFailure):
            registry.put_approval_pack(self.make_pack(ref).model_copy(update={"label": "garbage"}))
        with pytest.raises(errors.SchemaFailure):
            registry.put_impact_report(make_impact(ref.rule_hash).model_copy(update={"fire_rate": 0.025}), "case-1")
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        with pytest.raises(errors.SchemaFailure):
            registry.record_deployment("case-1", self.receipt(ref).model_copy(update={"published_at": "x"}), aid)
        with pytest.raises(errors.SchemaFailure):
            registry.put_mapping("case-1", make_mapping().model_copy(update={"verdict": "MAYBE"}))

    def test_a_blank_author_is_refused(self, registry):
        with pytest.raises(errors.SchemaFailure):
            registry.put_rule_version(make_rule(), "case-1", "  ")

    # -- review 2: approvals belong to the rule's own case; identities are compared robustly --
    def test_a_rule_cannot_be_approved_under_another_case(self, registry):
        ref = self.seed(registry)  # authored in case-1
        with pytest.raises(errors.Conflict):
            registry.record_approval("case-X", ref, self.decision(ref))

    @pytest.mark.parametrize("approver", ["ＡＧＥＮＴ", "agent​", "ag ent", "\tAgent\n"])
    def test_self_approval_check_survives_unicode_and_hidden_characters(self, registry, approver):
        ref = self.seed(registry, author="agent")
        with pytest.raises(errors.PolicyViolation):
            registry.record_approval("case-1", ref, self.decision(ref, approver=approver))

    # -- review 3: clause identity and what a pack may claim --
    def test_a_second_circular_cannot_take_over_an_existing_clause_id(self, registry):
        registry.put_circular(make_circular())
        rival_clause = Clause(id=CLAUSE_ID, circular_id="CIR-OTHER", path=["x"], text="different text")
        rival = Circular(id="CIR-OTHER", content_hash=H, title="Other", clauses=[rival_clause])
        with pytest.raises(errors.Conflict):
            registry.put_circular(rival)
        assert registry.get_clause(CLAUSE_ID).text == CLAUSE_TEXT  # untouched
        with pytest.raises(errors.NotFound):  # nothing from the refused circular was kept
            registry.get_circular("CIR-OTHER")

    def test_a_circular_cannot_be_redefined_but_can_be_re_put_unchanged(self, registry):
        registry.put_circular(make_circular())
        registry.put_circular(make_circular())  # identical: idempotent
        with pytest.raises(errors.Conflict):
            registry.put_circular(make_circular().model_copy(update={"title": "Another title"}))
        assert registry.get_circular(CIRCULAR_ID).title == "Cash reporting"

    def test_a_mapping_cannot_be_redefined_and_lineage_lists_mappings_in_id_order(self, registry):
        ref = self.seed(registry)
        later = f"mapping:{U3}"
        registry.put_mapping("case-1", make_mapping(id=later))
        registry.put_mapping("case-1", make_mapping())  # id U1, stored second
        with pytest.raises(errors.Conflict):
            registry.put_mapping("case-1", make_mapping(verdict="GAP"))
        assert registry.lineage(ref).mappings == [f"mapping:{U1}", later]

    # -- snapshot pins (owner decision 2026-12-10): the registry, not meta.json, says what a snapshot is --
    def test_a_snapshot_pin_round_trips_and_is_immutable(self, registry):
        pin = SnapshotPin(snapshot_id="snapshot:s1", snapshot_hash=H, label=Label.RESTRICTED, synthetic=False)
        assert registry.put_snapshot_pin(pin) == "snapshot:s1"
        assert registry.put_snapshot_pin(pin) == "snapshot:s1"  # identical: idempotent
        assert registry.get_snapshot_pin("snapshot:s1") == pin
        for other in (pin.model_copy(update={"snapshot_hash": "sha256:" + "1" * 64}),
                      pin.model_copy(update={"synthetic": True, "label": Label.PUBLIC}),
                      pin.model_copy(update={"label": Label.RESTRICTED, "synthetic": True})):
            with pytest.raises(errors.Conflict):
                registry.put_snapshot_pin(other)
        assert registry.get_snapshot_pin("snapshot:s1") == pin
        with pytest.raises(errors.NotFound):
            registry.get_snapshot_pin("snapshot:unknown")
        with pytest.raises(errors.SchemaFailure):
            registry.get_snapshot_pin("snapshot:a\x00b")
        later = pin.model_copy(update={"snapshot_id": "snapshot:s2", "expires_at": NOW})
        registry.put_snapshot_pin(later)
        assert registry.get_snapshot_pin("snapshot:s2").expires_at == NOW
        with pytest.raises(errors.Conflict):  # a different expiry is a different pin
            registry.put_snapshot_pin(later.model_copy(update={"expires_at": None}))

    def test_real_data_can_only_be_pinned_as_restricted(self, registry):
        for label in (Label.PUBLIC, Label.INTERNAL):
            with pytest.raises(errors.PolicyViolation):
                registry.put_snapshot_pin(
                    SnapshotPin(snapshot_id="snapshot:real", snapshot_hash=H, label=label, synthetic=False))
        registry.put_snapshot_pin(
            SnapshotPin(snapshot_id="snapshot:fake", snapshot_hash=H, label=Label.PUBLIC, synthetic=True))

    def test_a_clause_must_belong_to_the_circular_that_contains_it(self, registry):
        stray = Clause(id="CIR-A/1", circular_id="CIR-B", path=["1"], text="x")
        with pytest.raises(errors.SchemaFailure):
            registry.put_circular(Circular(id="CIR-A", content_hash=H, title="A", clauses=[stray]))

    def test_a_pack_may_only_list_impacts_of_its_own_rule(self, registry):
        v3 = self.seed(registry)
        v4 = registry.put_rule_version(make_rule(version=4, when="txn.type == 'cash_withdrawal'"), "case-1", "agent")
        v3_impact = make_impact(v3.rule_hash)
        registry.put_impact_report(v3_impact, "case-1")
        with pytest.raises(errors.Conflict):
            registry.put_approval_pack(self.make_pack(v4, impacts=(v3_impact.id,)))

    def test_a_pack_must_be_consistent_with_its_rule_and_case(self, registry):
        v3 = self.seed(registry)
        v4 = registry.put_rule_version(make_rule(version=4, when="txn.type == 'cash_withdrawal'"), "case-1", "agent")
        mismatched = self.make_pack(v3).model_copy(update={"lineage": Lineage(rule=v4)})
        with pytest.raises(errors.Conflict):
            registry.put_approval_pack(mismatched)
        with pytest.raises(errors.Conflict):
            registry.put_approval_pack(self.make_pack(v3, case_id="some-other-case"))

    # -- lineage: invariant 3 --
    def test_lineage_query_clause_to_deployment(self, registry):
        ref = self.seed(registry)
        mid = registry.put_mapping("case-1", make_mapping())
        rep = make_impact(ref.rule_hash)
        registry.put_impact_report(rep, "case-1")
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        did = registry.record_deployment(
            "case-1", Receipt(engine="sandbox", artifact_id="art-1", rule_hash=ref.rule_hash, published_at=NOW,
                              status="PUBLISHED"), aid)
        lin = registry.lineage(ref)
        assert lin.rule == ref
        assert lin.clauses == [f"clause:{CLAUSE_ID}"]
        assert lin.obligations == ["obligation:OBL-0142"]
        assert lin.policy_clause_ids == ["POL-AML-7/2"]
        assert lin.mappings == [mid]
        assert lin.impacts == [rep.id]
        assert lin.approvals == [aid]
        assert lin.deployments == [did]

    def test_lineage_before_any_approval_is_partial_not_an_error(self, registry):
        ref = self.seed(registry)
        lin = registry.lineage(ref)
        assert lin.approvals == [] and lin.deployments == [] and lin.obligations == ["obligation:OBL-0142"]

    def test_lineage_for_an_unknown_rule_is_not_found(self, registry):
        with pytest.raises(errors.NotFound):
            registry.lineage(RuleRef(rule_id="X-1", version=1, rule_hash=H))

    def test_lineage_ignores_other_versions(self, registry):
        v3 = self.seed(registry)
        v4 = registry.put_rule_version(make_rule(version=4, when="txn.type == 'cash_withdrawal'"), "case-1", "agent")
        registry.put_impact_report(make_impact(v3.rule_hash), "case-1")
        assert registry.lineage(v4).impacts == []

    # -- P1.3: cases and listing rules --
    def test_a_case_round_trips_and_put_case_is_idempotent(self, registry):
        assert registry.put_case(CaseInfo(id="case-2", requested_by="r", author="a")) == "case-2"
        registry.put_case(CaseInfo(id="case-2", requested_by="r", author="a"))
        assert registry.get_case("case-2") == CaseInfo(id="case-2", requested_by="r", author="a")
        with pytest.raises(errors.Conflict):
            registry.put_case(CaseInfo(id="case-2", requested_by="someone-else", author="a"))
        with pytest.raises(errors.NotFound):
            registry.get_case("case-nope")

    def test_a_case_needs_a_non_blank_requester_and_author(self, registry):
        with pytest.raises(errors.SchemaFailure):
            registry.put_case(CaseInfo(id="case-3", requested_by=" ", author="a"))

    def test_rules_mappings_and_impacts_need_an_existing_case(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        with pytest.raises(errors.NotFound):
            registry.put_rule_version(make_rule(), "case-missing", "agent")
        with pytest.raises(errors.NotFound):
            registry.put_mapping("case-missing", make_mapping())
        ref = registry.put_rule_version(make_rule(), "case-1", "agent")
        with pytest.raises(errors.NotFound):
            registry.put_impact_report(make_impact(ref.rule_hash), "case-missing")

    def test_list_rules_is_ordered_and_filtered(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        r3 = registry.put_rule_version(make_rule(), "case-1", "agent")
        r1 = registry.put_rule_version(make_rule(version=1, status="approved", rationale="An earlier wording."),
                                       "case-1", "agent")
        other = make_rule(id="AML-STR-002", version=1)
        other["action"] = {"type": "raise_alert", "queue": "STR", "severity": "high"}
        r_other = registry.put_rule_version(other, "case-1", "agent")
        assert registry.list_rules() == sorted([r3, r1, r_other], key=lambda r: (r.rule_id, r.version))
        assert [r.version for r in registry.list_rules(rule_id="AML-CTR-001")] == [1, 3]
        assert registry.list_rules(status="approved") == [r1]
        assert registry.list_rules(queue="STR") == [r_other]
        assert registry.list_rules(rule_id="nope") == []

    def test_duplicate_clause_ids_in_one_circular_are_refused(self, registry):
        c = make_circular()
        twin = Clause(id=CLAUSE_ID, circular_id=CIRCULAR_ID, path=["4", "4.2", "(c)"], text="Another sentence.")
        with pytest.raises(errors.SchemaFailure):
            registry.put_circular(c.model_copy(update={"clauses": [*c.clauses, twin]}))
        with pytest.raises(errors.NotFound):  # nothing was stored
            registry.get_circular(CIRCULAR_ID)

    # -- P1.3: behaviour the real database forces on every implementation --
    def test_a_raised_label_is_shown_on_read_and_an_identical_re_put_is_still_idempotent(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.set_label(f"circular:{CIRCULAR_ID}", Label.INTERNAL)
        registry.set_label("obligation:OBL-0142", Label.RESTRICTED)
        assert registry.get_circular(CIRCULAR_ID).label == Label.INTERNAL
        assert registry.get_obligations(["OBL-0142"])[0].label == Label.RESTRICTED
        registry.put_circular(make_circular())  # same content as first put: not a conflict
        registry.put_obligations("case-1", [make_obligation()])
        assert registry.get_circular(CIRCULAR_ID).label == Label.INTERNAL  # labels never go down

    def test_clauses_come_back_ordered_by_id(self, registry):
        c = make_circular()
        later = Clause(id=f"{CIRCULAR_ID}/9", circular_id=CIRCULAR_ID, path=["9"], text="Last.")
        first = Clause(id=f"{CIRCULAR_ID}/1", circular_id=CIRCULAR_ID, path=["1"], text="First.")
        registry.put_circular(c.model_copy(update={"clauses": [later, *c.clauses, first]}))
        got = registry.get_circular(CIRCULAR_ID)
        assert [x.id for x in got.clauses] == sorted(x.id for x in got.clauses)
        assert len(got.clauses) == 3

    @pytest.mark.parametrize("bad", [{"x": 1.5}, {"x": [0.1]}, {"x": {"y": 2.0}}])
    def test_free_form_obligation_fields_refuse_floats(self, registry, bad):
        registry.put_circular(make_circular())
        with pytest.raises(errors.SchemaFailure):
            registry.put_obligations("case-1", [make_obligation(condition=bad)])
        with pytest.raises(errors.SchemaFailure):
            registry.put_obligations("case-1", [make_obligation(extraction=bad)])

    def test_a_rule_id_stays_in_the_case_that_first_stored_it(self, registry):
        registry.put_case(CaseInfo(id="case-2", requested_by="r", author="a"))
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.put_rule_version(make_rule(), "case-1", "agent")
        with pytest.raises(errors.Conflict):
            registry.put_rule_version(make_rule(version=4, rationale="Changed."), "case-2", "agent")
        registry.put_rule_version(make_rule(version=4, rationale="Changed."), "case-1", "agent")  # same case is fine

    def test_a_new_version_with_identical_content_is_refused(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.put_rule_version(make_rule(), "case-1", "agent")
        with pytest.raises(errors.Conflict):  # the hash ignores version and status, so this would be a second row
            registry.put_rule_version(make_rule(version=4), "case-1", "agent")  # for one hash

    # -- P1.3 security review --
    def test_an_obligation_read_shows_the_label_it_inherits(self, registry):
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
        assert registry.get_obligations(["OBL-0142"])[0].label == Label.RESTRICTED  # the text is restricted too

    def test_a_deployment_cannot_be_recorded_again_with_other_facts(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        did = registry.record_deployment("case-1", self.receipt(ref), aid)
        assert registry.record_deployment("case-1", self.receipt(ref), aid) == did  # same facts: idempotent
        with pytest.raises(errors.Conflict):
            registry.record_deployment("case-1", self.receipt(ref, status="ACTIVE"), aid)

    def test_a_decision_cannot_be_recorded_again_with_another_comment(self, registry):
        ref = self.seed(registry)
        first = registry.record_approval("case-1", ref, self.decision(ref, comment="looks right"))
        assert registry.record_approval("case-1", ref, self.decision(ref, comment="looks right")) == first
        with pytest.raises(errors.Conflict):
            registry.record_approval("case-1", ref, self.decision(ref, comment="actually, rushed"))

    def test_content_addressed_ids_do_not_collide_on_a_separator(self, registry):
        ref = self.seed(registry)
        aid = registry.record_approval("case-1", ref, self.decision(ref))
        a = registry.record_deployment("case-1", self.receipt(ref, engine="e|x", artifact_id="y"), aid)
        b = registry.record_deployment("case-1", self.receipt(ref, engine="e", artifact_id="x|y"), aid)
        assert a != b

    def test_an_impact_report_whose_hash_does_not_match_its_content_is_refused(self, registry):
        ref = self.seed(registry)
        with pytest.raises(errors.SchemaFailure):
            registry.put_impact_report(make_impact(ref.rule_hash, result_hash=H), "case-1")

    # -- P1.3 review: what PostgreSQL cannot hold is refused everywhere --
    def test_text_with_a_nul_character_is_a_schema_failure(self, registry):
        c = make_circular()
        with pytest.raises(errors.SchemaFailure):
            registry.put_circular(c.model_copy(update={"title": "a\x00b"}))

    def test_integers_that_do_not_fit_the_database_are_schema_failures(self, registry):
        c = make_circular()
        far = Clause(id=f"{CIRCULAR_ID}/9", circular_id=CIRCULAR_ID, path=["9"], text="x", page=2**40)
        with pytest.raises(errors.SchemaFailure):
            registry.put_circular(c.model_copy(update={"clauses": [*c.clauses, far]}))
        registry.put_circular(c)
        with pytest.raises(errors.SchemaFailure):
            registry.put_obligations("case-1", [make_obligation(deadline_days=2**40)])

    def test_a_second_different_result_for_the_same_rule_snapshot_and_engine_is_refused(self, registry):
        ref = self.seed(registry)
        registry.put_impact_report(make_impact(ref.rule_hash), "case-1")
        twin = make_impact(ref.rule_hash, impact_id=f"impact:{U3}", fires=26)  # same pin, other numbers
        with pytest.raises(errors.Conflict):
            registry.put_impact_report(twin, "case-1")
        other_engine = make_impact(ref.rule_hash, impact_id=f"impact:{U3}", engine_version="ref-2.0")
        registry.put_impact_report(other_engine, "case-1")  # a different engine version is a different pin

    def test_a_mapping_cannot_move_to_another_case(self, registry):
        registry.put_case(CaseInfo(id="case-2", requested_by="r", author="a"))
        registry.put_circular(make_circular())
        registry.put_obligations("case-1", [make_obligation()])
        registry.put_mapping("case-1", make_mapping())
        registry.put_mapping("case-1", make_mapping())  # same case: idempotent
        with pytest.raises(errors.Conflict):
            registry.put_mapping("case-2", make_mapping())
