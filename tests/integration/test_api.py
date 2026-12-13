"""P6.2: the internal REST API on the inline workflow port (same steps and maker-checker rules as CaseWorkflow)."""
import base64
import hashlib
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from data.generator import generate
from services.agents.applicability import BankProfile
from services.api.app import create_app
from services.api.ports import InlinePort
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore
from tests.agents_helpers import GOOD_8A_RULE, TaskClient, emandate_extraction
from tests.helpers import default_gates

ROOT = Path(__file__).resolve().parents[2]
USERS = {"tok-analyst": ("ana", ["analyst"]), "tok-approver": ("appr", ["approver"]),
         "tok-auditor": ("aud", ["auditor"]), "tok-owner": ("own", ["policy_owner"]),
         "tok-analyst-approver": ("ana", ["approver"])}


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def api(tmp_path):
    reg, audit = InMemoryRegistry(), InMemoryAuditLog()
    store = ParquetSnapshotStore(tmp_path / "snap")
    create_and_pin(store, reg, "snapshot:api", generate(1500, seed=9), actor="registrar", synthetic=True,
                   masking="none")
    steps = CaseSteps(CaseDeps(
        registry=reg, audit=audit, documents=DocumentStore(tmp_path), profile=BankProfile(
            id="B", licence="scheduled_commercial_bank", products=["cards", "upi"], roles=["issuer"]),
        author=TaskClient({"extraction": emandate_extraction, "policy_mapping": {"verdict": "GAP", "cited": []},
                           "rule_authoring": GOOD_8A_RULE}),
        critic=TaskClient({"extraction_critic": {"findings": []}}, model="cloud-fast"),
        backtester=Backtester(store, registry=reg), snapshot_id="snapshot:api", effective_from=date(2026, 4, 21)))
    users = {hashlib.sha256(t.encode()).hexdigest(): v for t, v in USERS.items()}
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from services.approval.tokens import ApprovalService, TokenVault
    vault = TokenVault()
    approvals = ApprovalService(Ed25519PrivateKey.generate(), reg, vault)
    app_port = InlinePort(steps)
    app = create_app(users=users, port=app_port, registry=reg, audit=audit, upload_root=tmp_path,
                     approvals=approvals, gates=default_gates())
    client = TestClient(app)
    client.vault = vault
    client.port = app_port
    return client, reg, audit


def submit(c, case="case-1", tok="tok-analyst", key="k1", file="emandate-framework-2026.pdf", cid="RBI-EMANDATE-2026"):
    data = base64.b64encode((ROOT / "samples" / "rbi" / file).read_bytes()).decode()
    return c.post("/circulars", headers={**H(tok), "Idempotency-Key": key},
                  json={"case_id": case, "circular_id": cid, "content_b64": data})


def test_submit_to_decision_end_to_end_with_roles_and_idempotency(api):
    c, reg, audit = api
    r = submit(c)
    assert r.status_code == 202 and r.json()["status"] == "PendingApproval"
    assert submit(c).json() == r.json()                                   # same key: same answer, no second case
    case = c.get("/cases/case-1", headers=H("tok-approver")).json()
    ref = case["rule"]
    assert case["stage"] == "PendingApproval" and case["lineage"]["obligations"] and case["pack_id"].startswith("pack:")
    obs = c.get("/cases/case-1/obligations", headers=H("tok-owner")).json()["obligations"]
    assert len(obs) == 14 and all(o["span"] for o in obs)
    imp = c.get(f"/rules/{ref['rule_id']}/versions/{ref['version']}/impact", params={"case_id": "case-1"},
                headers=H("tok-auditor")).json()
    assert imp["rule_hash"] == ref["rule_hash"]
    url = f"/rules/{ref['rule_id']}/versions/{ref['version']}/decision"
    body = {"case_id": "case-1", "decision": "approve", "rule_hash": ref["rule_hash"]}
    # the requester (same subject "ana", even with an approver role) cannot decide: maker-checker
    assert c.post(url, headers={**H("tok-analyst-approver"), "Idempotency-Key": "d0"}, json=body).status_code == 403
    bad = c.post(url, headers={**H("tok-approver"), "Idempotency-Key": "d1"},
                 json={**body, "rule_hash": "sha256:" + "f" * 64})
    assert bad.status_code == 409
    ok = c.post(url, headers={**H("tok-approver"), "Idempotency-Key": "d2"}, json=body)
    assert ok.status_code == 200 and ok.json()["approval_id"].startswith("approval:")
    tok_ref = ok.json()["approval_ref"]
    assert tok_ref.startswith("token:") and c.vault.redeem(tok_ref).claims.rule_hash == ref["rule_hash"]
    assert "." not in ok.text.split("approval_ref")[1][:60]              # the signed token itself is never returned
    assert c.get("/cases/case-1", headers=H("tok-auditor")).json()["stage"] == "Approved"
    trail = c.get("/audit", params={"case_id": "case-1"}, headers=H("tok-auditor")).json()
    assert trail["verified"] and any(e["action"] == "pack.built" for e in trail["events"])


def test_roles_auth_and_input_checks(api):
    c, *_ = api
    assert c.get("/cases/x").status_code == 401
    assert c.get("/audit", headers=H("tok-analyst")).status_code == 403
    assert submit(c, tok="tok-approver").status_code == 403
    assert c.post("/circulars", headers=H("tok-analyst"), json={}).status_code == 400          # no idempotency key
    r = c.post("/circulars", headers={**H("tok-analyst"), "Idempotency-Key": "z"},
               json={"case_id": "../x", "circular_id": "C", "content_b64": "aGk="})
    assert r.status_code == 400
    assert c.get("/cases/nope", headers=H("tok-auditor")).status_code == 404


def test_withdrawn_circular_stops_at_not_applicable(api):
    c, *_ = api
    r = submit(c, case="case-k", file="kyc-amendment-2024.pdf", cid="RBI-KYC-AMEND-2024")
    assert r.json()["status"] == "NotApplicable"


def test_opa_maker_checker_runs_at_runtime_and_fails_closed(tmp_path, api):
    from services.governance.gates import OpaGates, find_opa
    c, reg, audit = api
    submit(c)
    ref = c.get("/cases/case-1", headers=H("tok-approver")).json()["rule"]
    url = f"/rules/{ref['rule_id']}/versions/{ref['version']}/decision"
    body = {"case_id": "case-1", "decision": "approve", "rule_hash": ref["rule_hash"]}
    users = {hashlib.sha256(t.encode()).hexdigest(): v for t, v in USERS.items()}

    def app_with(gates):
        return TestClient(create_app(users=users, port=c.port, registry=reg, audit=audit, upload_root=tmp_path,
                                     gates=gates))

    broken = app_with(OpaGates(opa_bin=str(tmp_path / "no-opa")))       # OPA unavailable -> denied, never allowed
    r = broken.post(url, headers={**H("tok-approver"), "Idempotency-Key": "o1"}, json=body)
    assert r.status_code == 403 and "opa" in r.text
    if find_opa():
        ok = app_with(OpaGates()).post(url, headers={**H("tok-approver"), "Idempotency-Key": "o2"}, json=body)
        assert ok.status_code == 200


def test_api_with_keycloak_tokens_enforces_roles_mfa_and_uses_the_stable_subject(tmp_path, api):
    from tests.unit.test_api_oidc import auth, token
    c, reg, audit = api
    app = create_app(port=c.port, registry=reg, audit=audit, upload_root=tmp_path, authenticate=auth(),
                     gates=default_gates())
    k = TestClient(app)
    analyst = token(sub="sub-analyst", realm_access={"roles": ["analyst"]}, amr=["pwd"])
    data = base64.b64encode((ROOT / "samples/rbi/emandate-framework-2026.pdf").read_bytes()).decode()
    r = k.post("/circulars", headers={"Authorization": f"Bearer {analyst}", "Idempotency-Key": "x1"},
               json={"case_id": "case-o", "circular_id": "RBI-EMANDATE-2026", "content_b64": data})
    assert r.status_code == 202
    ref = k.get("/cases/case-o", headers={"Authorization": f"Bearer {analyst}"}).json()["rule"]
    url = f"/rules/{ref['rule_id']}/versions/{ref['version']}/decision"
    body = {"case_id": "case-o", "decision": "approve", "rule_hash": ref["rule_hash"]}
    no_mfa = token(sub="sub-bob", realm_access={"roles": ["approver"]}, amr=["pwd"])
    assert k.post(url, headers={"Authorization": f"Bearer {no_mfa}", "Idempotency-Key": "x2"},
                  json=body).status_code == 403
    same_person = token(sub="sub-analyst", realm_access={"roles": ["approver"]}, amr=["otp"])
    assert k.post(url, headers={"Authorization": f"Bearer {same_person}", "Idempotency-Key": "x3"},
                  json=body).status_code == 403                        # requester, now with an approver token
    bob = token(sub="sub-bob", realm_access={"roles": ["approver"]}, amr=["pwd", "otp"])
    assert k.post(url, headers={"Authorization": f"Bearer {bob}", "Idempotency-Key": "x4"},
                  json=body).status_code == 200
    assert k.get("/cases/case-o", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_an_idempotency_key_cannot_be_reused_for_another_request_and_bad_decisions_are_400(api):
    c, *_ = api
    submit(c)
    ref = c.get("/cases/case-1", headers=H("tok-approver")).json()["rule"]
    url = f"/rules/{ref['rule_id']}/versions/{ref['version']}/decision"
    body = {"case_id": "case-1", "decision": "approve", "rule_hash": ref["rule_hash"]}
    assert c.post(url, headers={**H("tok-approver"), "Idempotency-Key": "same"},
                  json={**body, "decision": "banana"}).status_code == 400          # not a 500
    assert c.get("/cases/case-1", headers=H("tok-auditor")).json()["stage"] == "PendingApproval"
    ok = c.post(url, headers={**H("tok-approver"), "Idempotency-Key": "k-dec"}, json=body)
    assert ok.status_code == 200
    again = c.post(url, headers={**H("tok-approver"), "Idempotency-Key": "k-dec"}, json=body)
    assert again.json() == ok.json()                                                 # same request: same answer
    other = c.post("/cases/case-1/rollout/halt", headers={**H("tok-approver"), "Idempotency-Key": "k-dec"})
    assert other.status_code == 422                                                  # other request: refused
