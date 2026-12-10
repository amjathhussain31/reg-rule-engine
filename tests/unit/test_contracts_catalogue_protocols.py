"""P1.1 commit 3: activity catalogue (27.5) and protocol signatures (27.6)."""
from __future__ import annotations

import inspect

from services.contracts import activities as act
from services.contracts import protocols as proto
from services.contracts.models import SHARED_MODELS
from services.workflow.temporal import models as wf

# name -> (queue, idempotency key), transcribed from the 27.5 table
SPEC_27_5 = {
    "ingest_circular": ("agents-light", "content_hash"),
    "check_applicability": ("agents-gpu", "circular hash + profile hash"),
    "extract_obligations": ("agents-gpu", "circular hash + prompt version"),
    "map_policies": ("agents-gpu", "obligation ids + policy index version"),
    "author_rule": ("agents-gpu", "mapping ids + prompt version"),
    "validate_rule": ("agents-light", "rule hash"),
    "run_backtest": ("backtest", "rule hash + snapshot hash"),
    "build_evidence_pack": ("agents-light", "rule hash + impact id"),
    "evaluate_gates": ("agents-light", "pack id"),
    "issue_approval_token": ("agents-light", "case + decision"),
    "record_audit": ("any", "event hash"),
    "publish_rule": ("deploy", "rule hash + engine"),
    "activate_rule": ("deploy", "receipt + mode + scope"),
    "deactivate_rule": ("deploy", "receipt"),
    "monitor_check": ("monitor", "rollout + stage + tick"),
}


def test_catalogue_matches_the_spec_table():
    assert set(act.CATALOGUE) == set(SPEC_27_5)
    for name, (queue, key) in SPEC_27_5.items():
        spec = act.CATALOGUE[name]
        assert spec.name == name
        assert (spec.queue, spec.idempotency_key) == (queue, key), name


def test_queue_constants_agree_with_the_workflow_package():
    assert act.TQ_AGENTS_LIGHT == wf.TQ_AGENTS_LIGHT
    assert act.TQ_AGENTS_GPU == wf.TQ_AGENTS_GPU
    assert act.TQ_BACKTEST == wf.TQ_BACKTEST
    assert act.TQ_DEPLOY == wf.TQ_DEPLOY


def test_only_the_deploy_activities_run_on_the_deploy_queue():
    """Invariant 1: only services/deployment can reach rule engines."""
    on_deploy = {n for n, s in act.CATALOGUE.items() if s.queue == act.TQ_DEPLOY}
    assert on_deploy == {"publish_rule", "activate_rule", "deactivate_rule"}


def test_publish_rule_requires_an_approval_token_input():
    assert "token" in act.CATALOGUE["publish_rule"].inputs  # invariant 4


def test_activity_payloads_carry_ids_and_hashes_not_documents():
    """27.2: references, not payloads. No input or output may be a free-form document or dict of content."""
    banned_names = {"text", "document", "content", "rule"}
    for name, spec in act.CATALOGUE.items():
        assert not (banned_names & set(spec.inputs)), name


def test_models_referenced_by_the_catalogue_exist():
    for spec in act.CATALOGUE.values():
        for t in (*spec.inputs.values(), spec.output):
            if inspect.isclass(t) and t.__module__.startswith("services.contracts.models"):
                assert t.__name__ in SHARED_MODELS


# ---- protocols (27.6) ----

def methods(cls) -> set[str]:
    return {n for n, _ in inspect.getmembers(cls, inspect.isfunction) if not n.startswith("_")}


def test_registry_protocol_has_the_icd1_methods():
    assert methods(proto.Registry) == {
        "put_case", "get_case", "put_snapshot_pin", "get_snapshot_pin", "list_rules", "put_circular", "get_circular",
        "get_clause", "put_obligations", "get_obligations", "put_mapping",
        "get_mappings", "put_rule_version", "get_rule_version", "put_impact_report", "get_impact_report",
        "put_approval_pack", "get_approval_pack", "record_approval", "record_deployment", "label_of", "set_label",
        "lineage",
    }


def test_other_protocols_have_the_spec_methods():
    assert methods(proto.RuleService) == {"validate", "diff", "backtest"}
    assert methods(proto.SnapshotStore) == {"list", "meta"}
    assert methods(proto.GatePolicy) == {"evaluate"}
    assert methods(proto.EvidencePackBuilder) == {"build"}
    assert methods(proto.ApprovalService) == {"issue"}
    assert methods(proto.TokenVerifier) == {"verify"}
    assert methods(proto.GatewayClient) == {"chat"}
    assert methods(proto.AuditLog) == {"append"}
    assert methods(proto.PolicyIndex) == {"search"}


def test_protocols_are_runtime_checkable():
    class Nope:
        pass

    assert not isinstance(Nope(), proto.Registry)
    assert not isinstance(Nope(), proto.TokenVerifier)


def test_token_verifier_signature_matches_icd5():
    params = list(inspect.signature(proto.TokenVerifier.verify).parameters)
    assert params == ["self", "token", "expected_rule_hash", "engine", "now"]


def test_gateway_chat_can_exclude_model_families():
    assert "exclude_families" in inspect.signature(proto.GatewayClient.chat).parameters
