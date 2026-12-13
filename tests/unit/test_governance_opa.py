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


# ---- P9.2 S5: the maker-checker is mandatory in the API and also works against an OPA server -------------------------
def test_create_app_refuses_to_start_without_opa_gates(tmp_path):
    from services.api.app import create_app
    for bad in (None, object()):
        with pytest.raises(ValueError, match="gates"):
            create_app(users={}, port=None, registry=None, audit=None, upload_root=tmp_path, gates=bad)


def test_opa_server_mode_decides_like_the_binary_and_fails_closed_when_the_server_is_down():
    import socket
    import subprocess
    import time
    import urllib.request

    OPA = find_opa()
    if OPA is None:
        pytest.skip("opa binary not available")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    case = {"requested_by": "maker", "author": "agent"}
    server = subprocess.Popen([OPA, "run", "--server", f"--addr=127.0.0.1:{port}", str(POLICIES)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        g = OpaGates(url=f"http://127.0.0.1:{port}")
        assert g.reachable()
        assert g.maker_checker(case, {"id": "checker", "roles": ["approver"]}, "approve") == (True, [])
        ok, why = g.maker_checker(case, {"id": "maker", "roles": ["approver"]}, "approve")
        assert not ok and any("requester" in w for w in why)
    finally:
        server.terminate()
        server.wait(timeout=10)
    down = OpaGates(url=f"http://127.0.0.1:{port}", opa_bin=OPA, timeout_s=1)    # server gone: denied, binary NOT used
    ok, why = down.maker_checker(case, {"id": "checker", "roles": ["approver"]}, "approve")
    assert not ok and "unreachable" in why[0] and not down.reachable()
    assert not OpaGates(url="file:///etc/passwd").maker_checker(case, {"id": "c", "roles": ["approver"]},
                                                                 "approve")[0]
