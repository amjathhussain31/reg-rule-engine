"""P1.1 commit 2: the shared models of Master Context 27.3."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from services.contracts import models as m

H = "sha256:" + "a" * 64
H2 = "sha256:" + "b" * 64
U = "123e4567-e89b-42d3-a456-426614174000"
T0 = "2027-03-01T10:00:00Z"
T1 = "2027-03-01T11:00:00Z"
REF = {"rule_id": "AML-CTR-001", "version": 3, "rule_hash": H}

SAMPLES: dict[str, dict] = {
    "RuleRef": REF,
    "Diagnostic": {"code": "E001", "severity": "error", "message": "bad", "path": "/scope"},
    "ValidationReport": {"ok": True, "rule_hash": H, "diagnostics": [], "lint": []},
    "Applicability": {
        "circular_id": "circular:CIR-1", "verdict": "applies",
        "reasons": [{"clause_id": "clause:CIR-1/4.2", "confidence": "0.9", "profile_fields_used": ["segment"]}],
    },
    "ClarificationRequest": {
        "id": "clar-1", "case_id": "case-1", "question": "Does this apply?", "clause_ids": ["clause:CIR-1/4.2"],
        "options": ["yes", "no"], "blocking": True,
    },
    "ObligationSetRef": {"obligation_ids": ["obligation:OBL-1"], "clarifications": []},
    "Mapping": {
        "id": f"mapping:{U}", "obligation_id": "obligation:OBL-1", "verdict": "COVERED",
        "policy_clause_ids": ["POL-1/2"], "policy_hashes": [H], "rule_ids": ["rule:AML-CTR-001@3"],
        "explanation": "covered", "required_fields": ["amount"], "backtestable": True,
    },
    "ImpactReport": {
        "id": f"impact:{U}", "rule_hash": H, "snapshot_id": "snapshot:s1", "snapshot_hash": H2,
        "engine_version": "ref-1.0", "records": 1000, "fires": 25, "fire_rate": "0.025",
        "delta_vs_current": {"current_rule_hash": H2, "fires_delta": 5, "fire_rate_delta": "0.005"},
        "by_segment": [{"segment": "retail", "records": 600, "fires": 10, "fire_rate": "0.0166"}],
        "top_new_alerts": [{"record_ref": "rec-****12", "fields": {"amount": "***"}}],
        "guardrail_flags": [], "result_hash": H, "label": "INTERNAL",
    },
    "RuleDiff": {"before": REF, "after": {**REF, "version": 4, "rule_hash": H2}, "changed_fields": ["scope"],
                 "semantic_summary": "threshold raised", "conflicts": []},
    "GateInput": {
        "case": {"id": "case-1", "requested_by": "maker", "author": "agent"},
        "rule": {"ref": REF, "risk_inputs": {"touches_str": True}},
        "impact_summary": {"fire_rate": "0.025"}, "guardrail_flags": [],
        "actor": {"id": "checker", "roles": ["approver"]}, "environment": "prod",
    },
    "GateResult": {"allow": True, "reasons": [], "risk_tier": "low", "required_approvals": 1},
    "Lineage": {"rule": REF, "clauses": ["clause:CIR-1/4.2"], "obligations": ["obligation:OBL-1"],
                "policy_clause_ids": ["POL-1/2"], "mappings": [f"mapping:{U}"], "impacts": [f"impact:{U}"],
                "approvals": [], "deployments": []},
    "ApprovalPack": {
        "id": f"pack:{U}", "case_id": "case-1", "rule": REF, "risk_rank": ["high: touches STR"],
        "lineage": {"rule": REF, "clauses": [], "obligations": [], "policy_clause_ids": [], "mappings": [],
                    "impacts": [], "approvals": [], "deployments": []},
        "diff": None, "impact_summary": {}, "open_questions": [], "critic_findings": [], "label": "INTERNAL",
    },
    "Decision": {"approver": "checker", "decision": "approve", "rule_hash": H, "comment": ""},
    "ApprovalToken": {
        "token": "opaque-signed-value-123",
        "claims": {"case_id": "case-1", "rule_id": "AML-CTR-001", "version": 3, "rule_hash": H,
                   "approver": "checker", "role": "approver", "target_engines": ["sandbox"], "max_stage": "shadow",
                   "issued_at": T0, "expires_at": T1, "nonce": "n-1"},
    },
    "Receipt": {"engine": "sandbox", "artifact_id": "art-1", "rule_hash": H, "published_at": T0, "status": "PUBLISHED"},
    "RolloutPlan": {
        "stages": [{"name": "canary-5", "percent": 5, "min_dwell": "1h", "check_interval": "5m"}],
        "tolerances": {"max_fire_rate_delta": "0.01"}, "breach_rules": ["fire_rate_delta > tolerance"],
    },
    "MonitorResult": {"healthy": True, "breaches": [], "metrics": {"fire_rate": 0.02}},
    "AuditEvent": {"ts": T0, "actor": "checker", "actor_role": "approver", "case_id": "case-1",
                   "action": "approval.decided", "object_ref": f"approval:{U}", "before_hash": None,
                   "after_hash": H, "detail": {"decision": "approve"}},
    "PolicyHit": {"chunk_id": "c1", "policy_clause_id": "POL-1/2", "policy_hash": H, "score": "0.83",
                  "label": "INTERNAL"},
    "CircularRef": {"circular_id": "circular:CIR-1", "content_hash": H, "clause_count": 12},
    "ChatResult": {"content": "ok", "model_used": "strong-1", "data_class": "INTERNAL"},
}

SPEC_27_3 = {
    "RuleRef", "Diagnostic", "ValidationReport", "Applicability", "ClarificationRequest", "ObligationSetRef",
    "Mapping", "ImpactReport", "RuleDiff", "GateInput", "GateResult", "ApprovalPack", "Decision", "ApprovalToken",
    "Receipt", "RolloutPlan", "MonitorResult", "AuditEvent", "PolicyHit",
}


def test_every_27_3_model_exists_and_has_a_sample():
    assert SPEC_27_3 <= set(m.SHARED_MODELS)
    assert set(SAMPLES) <= set(m.SHARED_MODELS)
    assert SPEC_27_3 <= set(SAMPLES)


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_valid_sample_validates_and_round_trips_json(name):
    cls = m.SHARED_MODELS[name]
    obj = cls.model_validate(SAMPLES[name])
    again = cls.model_validate_json(obj.model_dump_json())
    if name == "ApprovalToken":  # the secret is masked in JSON on purpose (see the leak test below)
        assert again.claims == obj.claims
    else:
        assert again == obj


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_unknown_fields_are_forbidden(name):
    with pytest.raises(ValidationError):
        m.SHARED_MODELS[name].model_validate({**SAMPLES[name], "surprise": 1})


def test_floats_are_rejected_for_decimal_fields_but_decimal_strings_pass():
    bad = {**SAMPLES["ImpactReport"], "fire_rate": 0.025}
    with pytest.raises(ValidationError):
        m.ImpactReport.model_validate(bad)
    assert str(m.ImpactReport.model_validate(SAMPLES["ImpactReport"]).fire_rate) == "0.025"


def test_confidence_and_score_are_bounded():
    for field, model in (("confidence", "Applicability"), ("score", "PolicyHit")):
        data = json.loads(json.dumps(SAMPLES[model]))
        if model == "Applicability":
            data["reasons"][0][field] = "1.5"
        else:
            data[field] = "-0.1"
        with pytest.raises(ValidationError):
            m.SHARED_MODELS[model].model_validate(data)


def test_ids_and_hashes_are_validated_inside_models():
    with pytest.raises(ValidationError):
        m.Mapping.model_validate({**SAMPLES["Mapping"], "id": "mapping:not-a-uuid"})
    with pytest.raises(ValidationError):
        m.Mapping.model_validate({**SAMPLES["Mapping"], "obligation_id": "clause:CIR-1/1"})  # wrong kind
    with pytest.raises(ValidationError):
        m.RuleRef.model_validate({**REF, "rule_hash": "sha256:short"})
    with pytest.raises(ValidationError):
        m.RuleRef.model_validate({**REF, "version": 0})


def test_ok_validation_report_needs_a_rule_hash():
    with pytest.raises(ValidationError):
        m.ValidationReport.model_validate({"ok": True, "diagnostics": [], "lint": []})
    m.ValidationReport.model_validate({"ok": False, "diagnostics": [SAMPLES["Diagnostic"]], "lint": []})


def test_approval_token_never_leaks_the_secret():
    tok = m.ApprovalToken.model_validate(SAMPLES["ApprovalToken"])
    secret = "opaque-signed-value-123"
    assert secret not in repr(tok) and secret not in str(tok)
    assert secret not in tok.model_dump_json()
    assert tok.token.get_secret_value() == secret


def test_approval_token_claims_are_time_ordered_and_utc():
    claims = SAMPLES["ApprovalToken"]["claims"]
    with pytest.raises(ValidationError):
        m.ApprovalToken.model_validate({**SAMPLES["ApprovalToken"], "claims": {**claims, "expires_at": T0}})
    with pytest.raises(ValidationError):  # naive timestamp
        m.ApprovalToken.model_validate(
            {**SAMPLES["ApprovalToken"], "claims": {**claims, "issued_at": "2027-03-01T10:00:00"}})
    ok = m.ApprovalToken.model_validate(SAMPLES["ApprovalToken"])
    assert ok.claims.expires_at - ok.claims.issued_at == timedelta(hours=1)
    assert ok.claims.issued_at.tzinfo is not None and ok.claims.issued_at.utcoffset() == timedelta(0)


def test_audit_event_actions_come_from_the_icd8_vocabulary():
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "action": "made.up"})
    for a in ("case.received", "model.call", "deploy.rolled_back", "auth.denied"):
        assert a in m.AUDIT_ACTIONS


@pytest.mark.parametrize("detail", [
    {"prompt": "anything"},
    {"text": "document text"},
    {"token": "x"},
    {"note": "x" * 600},  # long strings are probably document text
    {"rate": 0.5},  # floats not allowed in audit detail
])
def test_audit_detail_rejects_sensitive_or_unbounded_content(detail):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": detail})


def test_audit_event_timestamp_must_be_aware():
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "ts": "2027-03-01T10:00:00"})
    assert m.AuditEvent.model_validate(SAMPLES["AuditEvent"]).ts == datetime(2027, 3, 1, 10, tzinfo=UTC)


def test_gate_result_and_label_values():
    with pytest.raises(ValidationError):
        m.GateResult.model_validate({**SAMPLES["GateResult"], "risk_tier": "extreme"})
    with pytest.raises(ValidationError):
        m.ImpactReport.model_validate({**SAMPLES["ImpactReport"], "label": "SECRET"})


# ---- review fixes: audit guard, frozen models, floats in free-form dicts, honest JSON Schemas ----

@pytest.mark.parametrize("key", [
    "apiKey", "api-key", "access_token", "private_key", "Authorization_header", "bearer", "span_text", "clause_text",
    "body", "Prompt", "document", "message",
])
def test_audit_detail_rejects_sensitive_key_variants(key):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": {key: "x"}})


@pytest.mark.parametrize("key", ["decision", "rule_id", "item_count", "content_hash", "span_hash", "clause_id"])
def test_audit_detail_allows_ordinary_keys(key):
    value = H if key.endswith("hash") else "ok"
    m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": {key: value}})


@pytest.mark.parametrize("detail", [
    {"blob": b"x" * 10_000},
    {"pair": (0.5,)},
    {"nested": {"deep": [{"f": 0.1}]}},
    {"items": {"a", "b"}},
])
def test_audit_detail_rejects_bytes_floats_in_tuples_and_sets(detail):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": detail})


def test_models_are_frozen():
    ref = m.RuleRef.model_validate(REF)
    with pytest.raises(ValidationError):
        ref.rule_hash = "garbage"
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate(SAMPLES["AuditEvent"]).actor = "someone-else"


def test_audit_log_revalidates_so_tampered_events_are_refused():
    from services.contracts.fakes.audit import InMemoryAuditLog

    ev = m.AuditEvent.model_validate(SAMPLES["AuditEvent"])
    ev.detail["prompt"] = "secret prompt"  # the dict itself is still mutable after validation
    with pytest.raises(ValidationError):
        InMemoryAuditLog().append(ev)


@pytest.mark.parametrize("model, path", [
    ("GateInput", ("rule", "risk_inputs")), ("GateInput", ("impact_summary",)),
    ("ApprovalPack", ("impact_summary",)),
])
def test_floats_are_rejected_in_free_form_money_dicts(model, path):
    data = json.loads(json.dumps(SAMPLES[model]))
    target = data
    for p in path[:-1]:
        target = target[p]
    target[path[-1]] = {"amount": 1000000.01}
    with pytest.raises(ValidationError):
        m.SHARED_MODELS[model].model_validate(data)
    target[path[-1]] = {"amount": "1000000.01"}
    m.SHARED_MODELS[model].model_validate(data)


def test_json_schemas_describe_what_the_models_accept():
    """Decimals are strings and ids/hashes carry patterns, independent of the installed pydantic version."""
    schema = m.ImpactReport.model_json_schema()
    assert schema["properties"]["fire_rate"]["type"] == "string"
    assert schema["properties"]["result_hash"]["pattern"] == "^sha256:[0-9a-f]{64}$"
    assert schema["properties"]["id"]["pattern"].startswith("^impact:")
    assert m.PolicyHit.model_json_schema()["properties"]["score"]["type"] == "string"


# ---- review 2: audit keys and sizes, decimal strings agree with the schema ----

def test_audit_detail_rejects_long_or_odd_keys_and_oversized_details():
    for detail in ({"x" * 100: 1}, {"has space": 1}, {"a/b": 1}, {"é": 1}):
        with pytest.raises(ValidationError):
            m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": detail})
    chunks = {f"k{i}": "y" * 400 for i in range(20)}  # each value is under 512 chars, the total is not
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": chunks})


@pytest.mark.parametrize("key", ["span", "excerpt", "quote", "secret_id", "api_key_id", "token_hash"])
def test_audit_detail_rejects_more_content_and_secret_keys_with_unchecked_values(key):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": {key: "hunter2"}})


def test_audit_detail_reference_keys_must_hold_references():
    ok = {"content_hash": H, "clause_id": "CIR-1/4.2", "item_count": 3, "text_id": "T-1", "content_count": 3}
    m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": ok})
    for bad in ({"content_hash": "not a hash"}, {"text_id": "this is a long sentence of document text"},
                {"content_count": "three"}):
        with pytest.raises(ValidationError):
            m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": bad})


@pytest.mark.parametrize("value", ["1e3", "1E+3", "NaN", "Infinity", " 1", "0x10", "", 1, True])
def test_decimal_fields_accept_only_what_the_schema_pattern_allows(value):
    with pytest.raises(ValidationError):
        m.ImpactReport.model_validate({**SAMPLES["ImpactReport"], "fire_rate": value})


@pytest.mark.parametrize("value", ["-0", "0", "12.50", "-3.25"])
def test_decimal_fields_accept_plain_decimal_strings(value):
    m.ImpactReport.model_validate({**SAMPLES["ImpactReport"], "fire_rate": value})


def test_unit_fields_use_the_same_strictness():
    for bad in ("1e-1", "NaN", "2", "-0.5", 0):
        with pytest.raises(ValidationError):
            m.PolicyHit.model_validate({**SAMPLES["PolicyHit"], "score": bad})


# ---- review 3: legitimate audit details, canonical decimals, JSON-only values ----

def test_the_model_call_audit_fields_from_section_9_6_are_accepted():
    detail = {
        "call_id": "c-1", "task": "extract_obligations", "data_class": "INTERNAL",
        "input_artifacts": ["circular:CIR-1"], "deployment_mode": "private_endpoint", "candidates": ["strong-1"],
        "failover_chain": [], "model_used": "strong-1", "provider": "cloud", "input_hash": H, "output_hash": H2,
        "tokens": 1234, "latency_ms": 850, "outcome": "ok", "reason": "",
    }
    m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "action": "model.call", "detail": detail})


@pytest.mark.parametrize("key, value", [
    ("tokens", 10), ("prompt_tokens", 10), ("token_count", 10), ("idempotency_key", "req-123"),
    ("cache_key", "abc123"), ("keycloak_realm", "bank"), ("monkey", "x"),
])
def test_audit_detail_allows_counts_and_idempotency_keys_but_not_lookalike_false_positives(key, value):
    m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": {key: value}})


@pytest.mark.parametrize("key, value", [
    ("tokens", "abc.def.ghi"), ("tokens", True), ("key", "hunter2"), ("api_key", "hunter2"), ("signing_key", "x"),
    ("idempotency_key", "has a space"), ("cache_key", "x" * 200),
])
def test_audit_detail_still_rejects_secrets_in_these_places(key, value):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": {key: value}})


def test_decimals_serialise_in_one_canonical_plain_form():
    from decimal import Decimal

    rep = m.ImpactReport.model_validate({**SAMPLES["ImpactReport"], "fire_rate": Decimal("1E+2")})
    assert json.loads(rep.model_dump_json())["fire_rate"] == "100"
    assert rep.model_dump()["fire_rate"] == "100"
    assert json.loads(m.PolicyHit.model_validate({**SAMPLES["PolicyHit"], "score": Decimal("5E-1")})
                      .model_dump_json())["score"] == "0.5"


@pytest.mark.parametrize("detail", [
    {"when": datetime(2027, 3, 1, tzinfo=UTC)}, {"o": object()}, {"d": {"x": object()}},
])
def test_audit_detail_accepts_only_json_values(detail):
    with pytest.raises(ValidationError):
        m.AuditEvent.model_validate({**SAMPLES["AuditEvent"], "detail": detail})
