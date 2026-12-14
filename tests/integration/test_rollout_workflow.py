"""P9.2 S2: `RolloutWorkflow` under Temporal with real activities on all four queues (deploy, governance, monitor,
orchestration). Needs Temporal's time-skipping test server (downloaded on first use; CI runs it, a sandbox without the
host skips). The `rig` test runs everywhere and covers all of it except the Temporal server itself."""
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment

from services.api.auth import Principal
from services.approval.tokens import ApprovalService, TokenVault, TokenVerifier
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import CaseInfo, Decision, RolloutPlan, RolloutStage, RuleRef
from services.deployment import worker as deploy_worker
from services.deployment.engine import SandboxAdapter
from services.deployment.service import DeploymentService
from services.governance.gates import OpaGates
from services.rollout import activities as act
from services.rollout.worker import TQ_ORCHESTRATION, build_rollout_workers
from services.rollout.workflow import RollbackInput, RollbackWorkflow, RolloutInput, RolloutWorkflow
from tests.unit.test_rollout import claims
from tests.unit.test_sandbox_engine import full

OPA = os.environ.get("OPA_BIN") or shutil.which("opa")
pytestmark = pytest.mark.skipif(OPA is None, reason="opa binary not available")
NOW = datetime(2026, 12, 12, tzinfo=UTC)
PLAN = RolloutPlan(stages=[
    RolloutStage(name="shadow", percent=0, min_dwell="2h", check_interval="1h"),
    RolloutStage(name="canary-50", percent=50, min_dwell="2h", check_interval="1h"),
    RolloutStage(name="live", percent=100, min_dwell="2h", check_interval="1h"),
], tolerances={"alert_rate_relative": "0.25"})


class Rig:
    """One approved rule version in the sandbox engine, a token per stage, all activity sets wired."""

    def __init__(self, breach_stage=None):
        self.ad = SandboxAdapter(clock=lambda: NOW)
        art = self.ad.translate(full(version=2))
        self.receipt = self.ad.publish(art, claims(art))
        self.hash = art.rule_hash
        self.breach_stage, self.audit, self.reg = breach_stage, InMemoryAuditLog(), InMemoryRegistry()
        self.reg.put_case(CaseInfo(id="c", requested_by="maker", author="agent"))
        key, self.vault = Ed25519PrivateKey.generate(), TokenVault()
        self.svc = ApprovalService(key, self.reg, self.vault, max_stage="shadow", clock=lambda: NOW)
        ref = RuleRef(rule_id="R-1", version=2, rule_hash=self.hash)
        dec = Decision(approver="checker", decision="approve", rule_hash=self.hash)
        who = Principal("checker", frozenset({"approver"}))
        self.tokens = {"shadow": self.svc.issue("c", ref, dec, who),
                       "canary": self.svc.issue_stage("c", ref, dec, who, "canary", 1),
                       "live": self.svc.issue_stage("c", ref, dec, who, "live", 1)}
        self.deploy = DeploymentService(self.reg, self.audit, self.vault, TokenVerifier(key.public_key()),
                                        {"sandbox": self.ad}, clock=lambda: NOW)
        pack = SimpleNamespace(rule=ref, lineage=SimpleNamespace(impacts=["impact:1"]),
                               impact_summary={"critical": False}, critic_findings=[])
        rep = SimpleNamespace(rule_hash=self.hash, guardrail_flags=[])
        registry = SimpleNamespace(get_approval_pack=lambda _i: pack, get_impact_report=lambda _i: rep)
        self.ctx = act.RolloutContext(registry=registry, audit=self.audit, gates=OpaGates(opa_bin=OPA),
                                      approvers_of=self.svc.approvers_of, acknowledged_of=self.svc.acknowledged_of,
                                      observe=self.observe, clock=lambda: NOW)

    def observe(self, rule_hash, stage):
        bad = stage == self.breach_stage
        return act.Observation(alerts=400 if bad else 10, records=1000)    # expected rate 0.01, tolerance 25 %

    def rollout_input(self):
        return RolloutInput(case_id="c", rule_id="R-1", version=2, rule_hash=self.hash,
                            engine="sandbox", receipt=self.receipt.model_dump(mode="json"),
                            plan=PLAN.model_dump(mode="json"), stage_tokens=self.tokens, pack_id="pack:1",
                            expected_rate="0.01")


def test_rig_covers_every_activity_the_workflow_calls_without_a_server():
    r = Rig()
    env = ActivityEnvironment()
    rec = r.receipt.model_dump(mode="json")
    act.configure(r.ctx)
    deploy_worker.configure(r.deploy)
    try:
        for stage, hist in (("shadow", []), ("canary-50", ["shadow"]), ("live", ["shadow", "canary-50"])):
            if stage != "shadow":
                assert env.run(act.evaluate_gates, "c", r.hash, stage, hist, "pack:1")["allow"]
            mode = "shadow" if stage == "shadow" else ("live" if stage == "live" else "canary")
            env.run(deploy_worker.activate_rule, rec, mode, 50 if mode == "canary" else 100, r.tokens[mode])
            assert env.run(act.monitor_check, "c", r.hash, stage, "0.01")["healthy"]
        assert r.ad.current("R-1") == (r.hash, "live")
        env.run(act.record_rollout_audit, "c", "deploy.activated", {"stage": "live", "state": "completed"})
        assert env.run(deploy_worker.deactivate_rule, rec, r.tokens["shadow"]) is True
        assert r.ad.current("R-1") is None
        r.breach_stage = "canary-50"
        assert not env.run(act.monitor_check, "c", r.hash, "canary-50", "0.01")["healthy"]
    finally:
        act.configure(None)
        deploy_worker.configure(None)


@pytest.fixture
async def env():
    try:
        e = await WorkflowEnvironment.start_time_skipping()
    except RuntimeError as err:
        pytest.skip(f"Temporal test server unavailable: {err}")
    yield e
    await e.shutdown()


async def serve(env, rig):
    ex = ThreadPoolExecutor(max_workers=4)
    ws = build_rollout_workers(env.client, rig.ctx, rig.deploy, ex)
    for w in ws:
        await w.__aenter__()
    return ws, ex


async def stop(ws, ex):
    for w in reversed(ws):
        await w.__aexit__(None, None, None)
    ex.shutdown()
    act.configure(None)
    deploy_worker.configure(None)


async def test_rollout_runs_shadow_canary_live_under_temporal(env):
    rig = Rig()
    ws, ex = await serve(env, rig)
    try:
        out = await env.client.execute_workflow(RolloutWorkflow.run, rig.rollout_input(), id="ro-ok",
                                                task_queue=TQ_ORCHESTRATION)
        assert out["state"] == "completed" and out["history"] == ["shadow", "canary-50", "live"]
        assert rig.ad.current("R-1") == (rig.hash, "live")
        actions = [e.action for e in rig.audit.events]
        assert actions.count("gate.evaluated") == 2 and "deploy.activated" in actions
    finally:
        await stop(ws, ex)


async def test_breach_halts_rolls_back_and_waits_for_a_human_under_temporal(env):
    rig = Rig(breach_stage="canary-50")
    ws, ex = await serve(env, rig)
    try:
        h = await env.client.start_workflow(RolloutWorkflow.run, rig.rollout_input(), id="ro-breach",
                                            task_queue=TQ_ORCHESTRATION)
        for _ in range(100):
            st = await h.query(RolloutWorkflow.status)
            if st["state"] == "rolled_back":
                break
            await env.sleep(timedelta(minutes=30))  # dwell timers move only when time is advanced
        assert st["state"] == "rolled_back" and st["breaches"]
        assert rig.ad.current("R-1") is None                      # pointer flipped back, nothing deleted
        assert rig.hash in rig.ad.engine.artifacts
        await env.sleep(timedelta(days=2))                       # two simulated days: still waiting for a human
        assert (await h.query(RolloutWorkflow.status))["state"] == "rolled_back"   # never resumes by itself
        await h.signal(RolloutWorkflow.abandon)
        assert (await h.result())["state"] == "abandoned"
    finally:
        await stop(ws, ex)


async def test_human_rollback_of_a_live_rule_is_a_verified_pointer_flip(env):
    rig = Rig()
    ws, ex = await serve(env, rig)
    try:
        await env.client.execute_workflow(RolloutWorkflow.run, rig.rollout_input(), id="ro-live",
                                          task_queue=TQ_ORCHESTRATION)
        out = await env.client.execute_workflow(
            RollbackWorkflow.run, RollbackInput("c", rig.receipt.model_dump(mode="json"), rig.tokens["shadow"]),
            id="rb-1", task_queue=TQ_ORCHESTRATION)
        assert out == {"state": "rolled_back", "attempts": 1}
        assert rig.ad.current("R-1") is None and any(e.action == "deploy.rolled_back" for e in rig.audit.events)
    finally:
        await stop(ws, ex)
