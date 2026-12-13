"""P9.2 S2: the governance and monitor activities run on their own queues and fail closed. Run anywhere: activities
are called through Temporal's ActivityEnvironment (no server), the gates through the real Rego files and `opa`."""
import os
import shutil
from types import SimpleNamespace

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from services.contracts import errors
from services.contracts.fakes.audit import InMemoryAuditLog
from services.governance.gates import OpaGates
from services.rollout import activities as act

OPA = os.environ.get("OPA_BIN") or shutil.which("opa")
H = "sha256:" + "a" * 64


def ctx(flags=(), approvers=("a",), acked=(), observe=None, gates=None, critic=(), summary=None):
    pack = SimpleNamespace(rule=SimpleNamespace(rule_hash=H), lineage=SimpleNamespace(impacts=["impact:1"]),
                           impact_summary=({"new_rule": True, "critical": False} if summary is None else summary),
                           critic_findings=list(critic))
    rep = SimpleNamespace(rule_hash=H, guardrail_flags=list(flags))
    reg = SimpleNamespace(get_approval_pack=lambda _id: pack, get_impact_report=lambda _id: rep)
    c = act.RolloutContext(registry=reg, audit=InMemoryAuditLog(), gates=gates or OpaGates(opa_bin=OPA),
                           approvers_of=lambda _h: list(approvers), acknowledged_of=lambda _h: list(acked),
                           observe=observe or (lambda h, s: act.Observation(alerts=10, records=1000)))
    act.configure(c)
    return c


@pytest.fixture(autouse=True)
def _reset():
    yield
    act.configure(None)


def run(fn, *args):
    return ActivityEnvironment().run(fn, *args)


def test_stage_names_map_to_the_rego_stages_and_unknown_names_are_refused():
    assert [act.stage_target(s) for s in ("shadow", "canary-1", "canary-50", "live")] == \
        ["shadow", "canary", "canary", "live"]
    for bad in ("canary", "canary-x", "prod", ""):
        with pytest.raises(errors.SchemaFailure):
            act.stage_target(bad)


def test_completed_stages_are_those_of_the_current_attempt_only():
    h = ["shadow", "canary-1", "canary-10", "rolled_back", "resumed", "shadow"]
    assert act.completed_since_last_resume(h) == ["shadow"]
    assert act.completed_since_last_resume(["shadow", "canary-1"]) == ["shadow", "canary-1"]


@pytest.mark.skipif(OPA is None, reason="opa binary not available")
def test_gates_follow_the_rego_policy_with_registry_facts():
    ctx(approvers=["a"])
    ok = run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")
    assert ok["allow"] and ok["risk_tier"] == "low"
    assert not run(act.evaluate_gates, "c", H, "canary-1", [], "pack:1")["allow"]              # no shadow completed
    live = run(act.evaluate_gates, "c", H, "live", ["shadow", "canary-1"], "pack:1")
    assert live["allow"]                                      # canary-1 counts as a completed canary stage
    assert not run(act.evaluate_gates, "c", H, "live", ["shadow"], "pack:1")["allow"]          # no canary completed


@pytest.mark.skipif(OPA is None, reason="opa binary not available")
def test_blocking_flag_needs_two_distinct_approvers_and_an_acknowledgement():
    ctx(flags=["VOLUME: 40x"], approvers=["a"])
    d = run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")
    assert not d["allow"] and d["risk_tier"] == "high" and d["required_approvals"] == 2
    assert any("not acknowledged" in r for r in d["reasons"]) and any("distinct approvers" in r for r in d["reasons"])
    ctx(flags=["VOLUME: 40x"], approvers=["a", "A"], acked=["VOLUME: 40x"])                   # same person twice
    assert not run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")["allow"]
    ctx(flags=["VOLUME: 40x"], approvers=["a", "b"], acked=["VOLUME: 40x"])
    assert run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")["allow"]


def test_gates_fail_closed_without_opa_and_on_a_pack_for_another_rule():
    ctx(gates=OpaGates(opa_bin="/nonexistent/opa"))
    d = run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")
    assert not d["allow"] and "opa" in " ".join(d["reasons"]).lower()
    with pytest.raises(ApplicationError) as e:
        run(act.evaluate_gates, "c", "sha256:" + "b" * 64, "canary-1", ["shadow"], "pack:1")
    assert e.value.non_retryable
    with pytest.raises(ApplicationError):
        run(act.evaluate_gates, "c", H, "weird-stage", ["shadow"], "pack:1")


@pytest.mark.skipif(OPA is None, reason="opa binary not available")
def test_every_gate_decision_is_audited_without_content():
    c = ctx()
    run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")
    ev = c.audit.events[-1]
    assert ev.action == "gate.evaluated" and ev.detail["stage"] == "canary-1" and ev.detail["allow"] is True


def test_monitor_check_uses_the_band_and_an_unreadable_source_is_unhealthy():
    ctx()
    assert run(act.monitor_check, "c", H, "canary-1", "0.01")["healthy"]                    # 10/1000 = expected
    bad = run(act.monitor_check, "c", H, "canary-1", "0.001")
    assert not bad["healthy"] and "outside" in bad["breaches"][0]

    def boom(h, s):
        raise RuntimeError("engine down")
    ctx(observe=boom)
    out = run(act.monitor_check, "c", H, "canary-1", "0.01")
    assert not out["healthy"] and "unavailable" in out["breaches"][0]
    ctx(observe=lambda h, s: act.Observation(0, 0, adapter_ok=False))
    assert not run(act.monitor_check, "c", H, "shadow", "0.01")["healthy"]
    ctx()
    assert not run(act.monitor_check, "c", H, "shadow", "not-a-number")["healthy"]


def test_record_rollout_audit_appends_and_refuses_secret_like_detail():
    c = ctx()
    run(act.record_rollout_audit, "c", "deploy.halted", {"stage": "canary-10", "breaches_count": 1})
    run(act.record_rollout_audit, "c", "rollout_note", {"stage": "x"})                          # prefixed with stage.
    assert [e.action for e in c.audit.events] == ["deploy.halted", "stage.rollout_note"]
    with pytest.raises(ApplicationError) as e:
        run(act.record_rollout_audit, "c", "deploy.halted", {"api_key": "x"})
    assert e.value.non_retryable


def test_unconfigured_worker_refuses_instead_of_guessing():
    act.configure(None)
    with pytest.raises(ApplicationError) as e:
        run(act.record_rollout_audit, "c", "deploy.halted", {})
    assert e.value.type == "NotConfigured"


@pytest.mark.skipif(OPA is None, reason="opa binary not available")
def test_unknown_criticality_is_treated_as_critical_and_needs_two_approvers():
    """Security review H1: a pack that does not say whether the obligation is critical must not lower the tier."""
    ctx(approvers=["a"], summary={})
    d = run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")
    assert not d["allow"] and d["risk_tier"] == "high" and d["required_approvals"] == 2
    ctx(approvers=["a", "b"], summary={})
    assert run(act.evaluate_gates, "c", H, "canary-1", ["shadow"], "pack:1")["allow"]
