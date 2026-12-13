"""P6.6 + the P6 gate script: circular in -> obligations -> rule -> backtest -> approval -> shadow, all audited."""
import base64
import hashlib
from datetime import date
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from data.generator import generate
from services.agents.applicability import BankProfile
from services.api.app import create_app
from services.api.ports import InlinePort
from services.approval.tokens import ApprovalService, TokenVault, TokenVerifier
from services.contracts import errors
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import RuleRef
from services.deployment.engine import SandboxAdapter
from services.deployment.service import DeploymentService
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore
from tests.agents_helpers import GOOD_8A_RULE, TaskClient, emandate_extraction
from tests.helpers import default_gates

ROOT = Path(__file__).resolve().parents[2]
USERS = {"t-ana": ("ana", ["analyst"]), "t-appr": ("appr", ["approver"]), "t-aud": ("aud", ["auditor"])}


@pytest.fixture
def world(tmp_path):
    reg, audit = InMemoryRegistry(), InMemoryAuditLog()
    store = ParquetSnapshotStore(tmp_path / "snap")
    create_and_pin(store, reg, "snapshot:gate", generate(2000, seed=12), actor="registrar", audit=audit,
                   synthetic=True, masking="none")
    steps = CaseSteps(CaseDeps(
        registry=reg, audit=audit, documents=DocumentStore(tmp_path),
        profile=BankProfile(id="B", licence="scheduled_commercial_bank", products=["cards"], roles=["issuer"]),
        author=TaskClient({"extraction": emandate_extraction, "policy_mapping": {"verdict": "GAP", "cited": []},
                           "rule_authoring": GOOD_8A_RULE}),
        critic=TaskClient({"extraction_critic": {"findings": []}}, model="cloud-fast"),
        backtester=Backtester(store, registry=reg), snapshot_id="snapshot:gate", effective_from=date(2026, 4, 21)))
    key, vault = Ed25519PrivateKey.generate(), TokenVault()
    api = TestClient(create_app(users={hashlib.sha256(t.encode()).hexdigest(): v for t, v in USERS.items()},
                                port=InlinePort(steps), registry=reg, audit=audit, upload_root=tmp_path,
                                approvals=ApprovalService(key, reg, vault), gates=default_gates()))
    sandbox = SandboxAdapter()
    deploy = DeploymentService(reg, audit, vault, TokenVerifier(key.public_key()), {"sandbox": sandbox})
    return api, deploy, sandbox, reg, audit


def H(t, key=None):
    return {"Authorization": f"Bearer {t}", **({"Idempotency-Key": key} if key else {})}


def run_to_approval(api):
    pdf = base64.b64encode((ROOT / "samples/rbi/emandate-framework-2026.pdf").read_bytes()).decode()
    api.post("/circulars", headers=H("t-ana", "s1"),
             json={"case_id": "case-g", "circular_id": "RBI-EMANDATE-2026", "content_b64": pdf})
    ref = api.get("/cases/case-g", headers=H("t-appr")).json()["rule"]
    out = api.post(f"/rules/{ref['rule_id']}/versions/{ref['version']}/decision", headers=H("t-appr", "d1"),
                   json={"case_id": "case-g", "decision": "approve", "rule_hash": ref["rule_hash"]}).json()
    return ref, out


def test_p6_gate_scripted_run_circular_to_shadow_all_audited(world):
    api, deploy, sandbox, reg, audit = world
    ref, dec = run_to_approval(api)
    dep = deploy.publish("case-g", ref, dec["approval_id"], dec["approval_ref"], "sandbox")
    assert dep["mode"] == "shadow" and sandbox.current(ref["rule_id"]) == (ref["rule_hash"], "shadow")
    lin = reg.lineage(RuleRef(**ref))
    assert lin.clauses and lin.obligations and lin.mappings and lin.impacts and lin.approvals and lin.deployments
    actions = [e.action for e in audit.events]
    for a in ("stage.snapshot_pinned", "case.received", "obligations.extracted", "mapping.created", "rule.drafted",
              "rule.validated", "backtest.completed", "pack.built", "deploy.published", "deploy.activated"):
        assert a in actions, a
    assert audit.verify().ok
    trail = api.get("/audit", params={"case_id": "case-g"}, headers=H("t-aud")).json()
    assert trail["verified"]


def test_token_is_single_use_bound_and_shadow_only(world):
    api, deploy, sandbox, reg, audit = world
    ref, dec = run_to_approval(api)
    with pytest.raises(errors.PolicyViolation, match="allows up to shadow"):
        deploy.publish("case-g", ref, dec["approval_id"], dec["approval_ref"], "sandbox", mode="live")
    # the failed attempt above did not consume the token? it did verify it: a token is single use either way
    with pytest.raises(errors.PolicyViolation, match="already used"):
        deploy.publish("case-g", ref, dec["approval_id"], dec["approval_ref"], "sandbox")
    assert sandbox.current(ref["rule_id"]) is None
    assert "auth.denied" in [e.action for e in audit.events]


def test_deploy_without_a_token_or_with_a_foreign_rule_is_rejected(world):
    api, deploy, sandbox, *_ = world
    ref, dec = run_to_approval(api)
    with pytest.raises(errors.NotFound):
        deploy.publish("case-g", ref, dec["approval_id"], "token:00000000-0000-0000-0000-000000000000", "sandbox")
    other = {**ref, "rule_hash": "sha256:" + "e" * 64}
    with pytest.raises(errors.PolicyViolation):
        deploy.publish("case-g", other, dec["approval_id"], dec["approval_ref"], "sandbox")
    assert sandbox.current(ref["rule_id"]) is None


def test_invariant_1_no_agent_gateway_or_workflow_code_imports_deployment_or_signing():
    import re
    bad = []
    scanned = [p for d in ("agents", "gateway", "workflow", "evaluation", "ingestion", "retrieval", "api")
               for p in (ROOT / "services" / d).rglob("*.py")]
    scanned += [ROOT / "services/rollout" / f for f in ("activities.py", "workflow.py", "core.py", "monitor.py")]
    for p in scanned:
        if re.search(r"services\.deployment|services\.approval|Ed25519PrivateKey", p.read_text()):
            bad.append(str(p.relative_to(ROOT)))
    assert bad == []


def test_deploy_activity_maps_policy_errors_to_non_retryable_and_serves_only_the_deploy_queue(world):
    from temporalio.exceptions import ApplicationError
    from temporalio.testing import ActivityEnvironment

    from services.deployment import worker
    from services.workflow.temporal.models import TQ_DEPLOY
    from services.workflow.temporal.worker import ROLES
    api, deploy, sandbox, *_ = world
    ref, dec = run_to_approval(api)
    worker.configure(deploy)
    try:
        out = ActivityEnvironment().run(worker.publish_rule, "case-g", ref, dec["approval_id"], dec["approval_ref"],
                                        "sandbox")
        assert out["mode"] == "shadow"
        with pytest.raises(ApplicationError) as ei:   # second use of the same token
            ActivityEnvironment().run(worker.publish_rule, "case-g", ref, dec["approval_id"], dec["approval_ref"],
                                      "sandbox")
        assert ei.value.non_retryable
    finally:
        worker.configure(None)
    assert worker.TQ_DEPLOY == TQ_DEPLOY and TQ_DEPLOY not in [q for q, _, _ in ROLES.values()]
