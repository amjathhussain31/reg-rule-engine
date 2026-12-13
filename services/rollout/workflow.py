"""RolloutWorkflow (P7.3, spec 8.4): Temporal driver of `run_rollout`. Durable timers (`workflow.sleep`), human signals
(halt, rollback, resume, abandon), query `status`. Activate/deactivate run on the `deploy` queue (deployment zone only),
monitoring on `monitor`, gates on `governance`. NOT RUN in this VM (no Temporal test server); the controller logic is
tested directly in tests/unit/test_rollout.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from services.contracts.models import RolloutPlan

    from .core import DEFAULT_PLAN, RolloutOps, RolloutStatus, Signals, run_rollout

TQ_DEPLOY, TQ_MONITOR, TQ_GOVERNANCE = "deploy", "monitor", "governance"
RETRY = RetryPolicy(maximum_attempts=3, non_retryable_error_types=["PolicyViolation", "SchemaFailure"])


@dataclass
class RolloutInput:
    case_id: str
    rule_id: str
    version: int
    rule_hash: str
    engine: str
    receipt: dict | None = None        # None: the workflow publishes first (publish_ref + approval_id below)
    plan: dict | None = None
    stage_tokens: dict | None = None   # mode (shadow/canary/live) -> `token:<uuid>` reference (deploy zone redeems)
    pack_id: str = ""                  # the approval pack the gates read (flags, critic findings), by id
    expected_rate: str = ""            # backtest fire rate (decimal string) the monitor compares against
    approval_id: str = ""              # the approval record the publication is booked against
    publish_ref: str = ""              # `token:<uuid>` for publication (single use, consumed by the deployment zone)


@workflow.defn
class RolloutWorkflow:
    def __init__(self) -> None:
        self.sig, self.st = Signals(), RolloutStatus()
        self.receipt: dict | None = None

    @workflow.run
    async def run(self, inp: RolloutInput) -> dict:
        if not inp.expected_rate or inp.expected_rate == "0":   # a monitor without an expectation judges nothing
            raise ApplicationError("expected_rate is required", type="SchemaFailure", non_retryable=True)
        plan = RolloutPlan.model_validate(inp.plan) if inp.plan else DEFAULT_PLAN

        async def act(name, args, queue, minutes=5):
            return await workflow.execute_activity(name, args=args, task_queue=queue, retry_policy=RETRY,
                                                   start_to_close_timeout=timedelta(minutes=minutes))

        receipt = inp.receipt
        if receipt is None:     # publish in the deployment zone (it consumes the approval token), then roll out
            ref = {"rule_id": inp.rule_id, "version": inp.version, "rule_hash": inp.rule_hash}
            pub = await act("publish_rule", [inp.case_id, ref, inp.approval_id, inp.publish_ref, inp.engine], TQ_DEPLOY)
            receipt = pub["receipt"]
        if receipt.get("rule_hash") != inp.rule_hash:   # gates and monitors must judge the rule that is activated
            raise ApplicationError("receipt and rule_hash differ", type="PolicyViolation", non_retryable=True)
        self.receipt = receipt

        tokens = inp.stage_tokens or {}
        ops = RolloutOps(
            activate=lambda mode, pct: act("activate_rule", [receipt, mode, pct, tokens.get(mode, "")], TQ_DEPLOY),
            deactivate=lambda: act("deactivate_rule", [receipt, tokens.get("shadow", "")], TQ_DEPLOY),
            monitor=lambda stage: act("monitor_check", [inp.case_id, inp.rule_hash, stage, inp.expected_rate],
                                      TQ_MONITOR),
            gate=lambda stage: act("evaluate_gates", [inp.case_id, inp.rule_hash, stage, list(self.st.history),
                                                      inp.pack_id], TQ_GOVERNANCE),
            audit=lambda action, detail: act("record_rollout_audit", [inp.case_id, action, detail], TQ_GOVERNANCE),
            sleep=workflow.sleep,
            wait_for=workflow.wait_condition,
        )
        st = await run_rollout(plan, ops, self.sig, self.st)
        return {"state": st.state, "stage": st.stage, "history": st.history, "breaches": st.breaches}

    @workflow.signal
    def halt(self) -> None:
        self.sig.halt = True

    @workflow.signal
    def rollback(self) -> None:
        self.sig.rollback = True

    @workflow.signal
    def resume(self) -> None:
        self.sig.resume = True

    @workflow.signal
    def abandon(self) -> None:
        self.sig.abandon = True

    @workflow.query
    def status(self) -> dict:
        return {"state": self.st.state, "stage": self.st.stage, "breaches": list(self.st.breaches),
                "history": list(self.st.history), "receipt": self.receipt}


@dataclass
class RollbackInput:
    case_id: str
    receipt: dict
    approval_ref: str      # `token:<uuid>` of any stage token for this rule hash (the deployment zone verifies it)


@workflow.defn
class RollbackWorkflow:
    """Human-requested rollback of a rule that is already live (the rollout workflow has ended by then). Invariant 6:
    a pointer flip to the previous immutable version, executed in the deployment zone and VERIFIED; up to 3 attempts."""

    @workflow.run
    async def run(self, inp: RollbackInput) -> dict:
        for attempt in range(1, 4):
            try:
                ok = await workflow.execute_activity(
                    "deactivate_rule", args=[inp.receipt, inp.approval_ref], task_queue=TQ_DEPLOY, retry_policy=RETRY,
                    start_to_close_timeout=timedelta(minutes=5))
            except ActivityError:      # e.g. the token expired: say so in the audit trail, never fail silently
                ok = False
                break
            if ok:
                await workflow.execute_activity(
                    "record_rollout_audit", args=[inp.case_id, "deploy.rolled_back", {"attempt": attempt,
                                                                                       "requested_by_human": True}],
                    task_queue=TQ_GOVERNANCE, retry_policy=RETRY, start_to_close_timeout=timedelta(minutes=5))
                return {"state": "rolled_back", "attempts": attempt}
        await workflow.execute_activity(
            "record_rollout_audit", args=[inp.case_id, "deploy.halted", {"rollback_verified": False}],
            task_queue=TQ_GOVERNANCE, retry_policy=RETRY, start_to_close_timeout=timedelta(minutes=5))
        return {"state": "rollback_unverified", "attempts": 3}
