"""Activity tests run anywhere. Workflow tests need Temporal's test server (downloaded on first use)
and are SKIPPED automatically when it cannot be started, e.g. in an offline sandbox."""
import asyncio
import copy
from concurrent.futures import ThreadPoolExecutor

import pytest
from temporalio.client import WorkflowUpdateFailedError
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment

from services.workflow.temporal import activities as act
from services.workflow.temporal.models import TQ_ORCHESTRATION, CaseInput, Decision
from services.workflow.temporal.worker import ROLES, build_worker
from services.workflow.temporal.workflows import CaseWorkflow


# ---------------------------------------------------------------- activities (always run)
def run_act(fn, *args):
    return ActivityEnvironment().run(fn, *args)


def test_validate_activity_returns_a_stable_hash_for_a_good_rule():
    h1 = run_act(act.validate_rule_activity, act.STUB_RULE)
    h2 = run_act(act.validate_rule_activity, copy.deepcopy(act.STUB_RULE))
    assert h1 == h2 and h1.startswith("sha256:")


def test_validate_activity_failure_is_non_retryable():
    bad = copy.deepcopy(act.STUB_RULE)
    bad["when"] = "txn.amount / 2 > 1"
    with pytest.raises(ApplicationError) as ei:
        run_act(act.validate_rule_activity, bad)
    assert ei.value.non_retryable and ei.value.type == "SchemaFailure"


def test_backtest_activity_runs_real_dsl_and_reports_agreement():
    res = run_act(act.backtest, act.STUB_RULE, 3000, 3)
    assert res["evaluators_agree"] and res["records"] == 3000 and res["fires"] >= 0
    assert res["rule_hash"] == run_act(act.validate_rule_activity, act.STUB_RULE)


def test_applicability_stub():
    assert run_act(act.check_applicability, "CIR-1")["applicable"] is True
    assert run_act(act.check_applicability, "NA-1")["applicable"] is False


def test_no_worker_in_this_package_serves_the_deploy_queue():
    from services.workflow.temporal.models import TQ_DEPLOY
    assert TQ_DEPLOY not in [q for q, _, _ in ROLES.values()]


# ---------------------------------------------------------------- workflow (needs test server)
@pytest.fixture
async def env():
    try:
        e = await WorkflowEnvironment.start_time_skipping()
    except RuntimeError as err:
        pytest.skip(f"Temporal test server unavailable: {err}")
    yield e
    await e.shutdown()


@pytest.fixture
async def workers(env):
    ex = ThreadPoolExecutor(max_workers=8)
    ws = [build_worker(env.client, role, ex) for role in ROLES]
    for w in ws:
        await w.__aenter__()
    yield
    for w in reversed(ws):
        await w.__aexit__(None, None, None)
    ex.shutdown()


async def start(env, circular="CIR-1", requested_by="maker"):
    return await env.client.start_workflow(
        CaseWorkflow.run, CaseInput(case_id=f"case-{circular}", circular_id=circular, requested_by=requested_by),
        id=f"wf-{circular}", task_queue=TQ_ORCHESTRATION)


async def wait_for_stage(handle, stage, timeout=60):
    for _ in range(int(timeout / 0.2)):
        if (await handle.query(CaseWorkflow.status))["stage"] == stage:
            return await handle.query(CaseWorkflow.status)
        await asyncio.sleep(0.2)
    raise AssertionError(f"never reached {stage}")


async def test_happy_path_waits_for_a_different_approver(env, workers):
    h = await start(env)
    st = await wait_for_stage(h, "PendingApproval")
    out = await h.execute_update(CaseWorkflow.decide, Decision("checker", "approve", st["rule_hash"]))
    assert out == "accepted"
    res = await h.result()
    assert res.status == "Approved" and res.approver == "checker" and res.backtest["evaluators_agree"]


async def test_self_approval_and_wrong_hash_are_rejected(env, workers):
    h = await start(env, "CIR-2")
    st = await wait_for_stage(h, "PendingApproval")
    with pytest.raises(WorkflowUpdateFailedError):
        await h.execute_update(CaseWorkflow.decide, Decision("maker", "approve", st["rule_hash"]))
    with pytest.raises(WorkflowUpdateFailedError):
        await h.execute_update(CaseWorkflow.decide, Decision("checker", "approve", "sha256:" + "f" * 64))
    assert (await h.query(CaseWorkflow.status))["stage"] == "PendingApproval"
    await h.execute_update(CaseWorkflow.decide, Decision("checker", "reject", st["rule_hash"]))
    assert (await h.result()).status == "Rejected"


async def test_not_applicable_circular_ends_without_approval(env, workers):
    h = await start(env, "NA-3")
    assert (await h.result()).status == "NotApplicable"
