from datetime import UTC, datetime, timedelta

import pytest

from services.contracts import errors
from services.contracts.models import ApprovalClaims
from services.deployment import conformance
from services.deployment.engine import SandboxAdapter, Unsupported, _body
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.schema import validate_rule
from tests.agents_helpers import GOOD_8A_RULE
from tests.helpers import make_rule, rec

NOW = datetime(2026, 12, 12, tzinfo=UTC)


def full(rule_id="R-1", version=1, **kw):
    r = {**GOOD_8A_RULE, "dsl_version": "1.0", "id": rule_id, "version": version, "status": "approved",
         "provenance": {"circular": "C", "clause": "8(a)", "obligation": "OBL-1", "span_hash": "sha256:ab"}}
    r.update(kw)
    return r


def claims_for(art, engines=("sandbox",)):
    return ApprovalClaims(case_id="c", rule_id=art.rule_id, version=art.version, rule_hash=art.rule_hash,
                          approver="checker", role="approver", target_engines=list(engines), max_stage="shadow",
                          issued_at=NOW, expires_at=NOW + timedelta(hours=1), nonce="n")


def test_publish_needs_a_matching_approval_and_shadow_raises_no_alerts():
    ad = SandboxAdapter(clock=lambda: NOW)
    art = ad.translate(full())
    with pytest.raises(errors.PolicyViolation):
        ad.publish(art, claims_for(ad.translate(full(when="txn.amount > 1"))))      # approval for another rule
    with pytest.raises(errors.PolicyViolation):
        ad.publish(art, claims_for(art, engines=("drools",)))
    receipt = ad.publish(art, claims_for(art))
    assert receipt.status == "PUBLISHED" and receipt.rule_hash == art.rule_hash
    ad.activate(receipt, "shadow")
    recs = [rec(1, "2026-05-01T10:00:00", "20000.00", txn__mandate="recurring", txn__auth="none",
                txn__purpose="retail")]
    ad.engine.run(recs)
    assert ad.engine.shadow_log == [(art.rule_hash, "t001")] and ad.engine.alerts == []


def test_rollback_is_a_pointer_flip_to_the_previous_immutable_version():
    ad = SandboxAdapter(clock=lambda: NOW)
    v1, v2 = ad.translate(full()), ad.translate(full(version=2, when="txn.amount > 5"))
    r1, r2 = ad.publish(v1, claims_for(v1)), ad.publish(v2, claims_for(v2))
    ad.activate(r1, "live")
    ad.activate(r2, "live")
    assert ad.current("R-1") == (v2.rule_hash, "live")
    ad.deactivate(r2)
    assert ad.current("R-1") == (v1.rule_hash, "live") and v2.rule_hash in ad.engine.artifacts   # nothing deleted
    ad.deactivate(r1)
    assert ad.current("R-1") is None


def test_tampered_artifact_is_refused():
    ad = SandboxAdapter()
    art = ad.translate(full())
    bad = art.__class__(art.engine, art.rule_id, art.version, art.rule_hash, art.body.replace("15000", "15001"))
    assert ad.validate(bad) and pytest.raises(errors.SchemaFailure, ad.publish, bad, claims_for(art))


def test_conformance_kit_passes_for_the_sandbox_and_catches_a_wrong_engine():
    ad = SandboxAdapter()

    def sandbox_eval(art, records):
        return evaluate_rule(validate_rule(_body(art)), records)

    rep = conformance.run(ad, sandbox_eval, n_rules=25, extra_rules=[make_rule()])
    assert rep.ok and rep.rules >= 26 and rep.unsupported == 0

    def off_by_one(art, records):           # an engine with a wrong boundary must be caught
        got = sandbox_eval(art, records)
        return {k: (not v if i == 0 else v) for i, (k, v) in enumerate(sorted(got.items()))}

    assert not conformance.run(ad, off_by_one, n_rules=5).ok


def test_unsupported_is_reported_not_approximated():
    class NoAggregates(SandboxAdapter):
        def translate(self, rule):
            if rule.get("aggregate"):
                raise Unsupported("no aggregates here")
            return super().translate(rule)

    rep = conformance.run(NoAggregates(), lambda a, r: evaluate_rule(validate_rule(_body(a)), r), n_rules=20,
                          extra_rules=[make_rule()])
    assert rep.unsupported >= 1 and not rep.mismatches
