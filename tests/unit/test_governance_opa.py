"""P7.1: Rego policies run by `opa test` and at runtime through `OpaGates` (skipped only if no opa binary)."""
import subprocess

import pytest
import yaml

from services.governance.gates import POLICIES, OpaGates, find_opa

pytestmark = pytest.mark.skipif(not find_opa(), reason="opa binary not found: set OPA_BIN (CI downloads it)")


def test_opa_test_suite_passes():
    out = subprocess.run([find_opa(), "test", str(POLICIES)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout[-2000:]
    assert "PASS" in out.stdout


def test_runtime_maker_checker():
    g = OpaGates()
    case = {"requested_by": "maker", "author": "agent:rule-author"}
    assert g.maker_checker(case, {"id": "checker", "roles": ["approver"]}, "approve") == (True, [])
    ok, why = g.maker_checker(case, {"id": "MAKER", "roles": ["approver"]}, "approve")
    assert not ok and "requester cannot decide their own case" in why


def test_runtime_prod_gate_and_tier():
    g = OpaGates()
    r = g.prod_gate({"target_stage": "canary", "rule": {}, "guardrail_flags": ["VOLUME_3X"], "acknowledged_flags": [],
                     "approvers": ["a"], "risk_inputs": {}})
    assert not r.allow and r.risk_tier == "high" and r.required_approvals == 2
    assert any("shadow" in x for x in r.reasons) and any("acknowledged" in x for x in r.reasons)


def test_the_real_routes_yaml_passes_the_gateway_route_policy():
    cfg = yaml.safe_load(open("policies/models/routes.yaml"))
    assert OpaGates().gateway_routes(cfg) == (True, [])


def test_fail_closed_when_opa_breaks(tmp_path):
    g = OpaGates(opa_bin=str(tmp_path / "missing-opa"))
    assert g.maker_checker({}, {}, "approve")[0] is False
    r = g.prod_gate({"target_stage": "shadow"})
    assert not r.allow and r.risk_tier == "high"
