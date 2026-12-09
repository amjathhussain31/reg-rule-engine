"""CaseWorkflow: one per circular. Temporal owns durability and time; LangGraph (WP7) will run
inside the agent activities. Workflow code is deterministic: no I/O, no clocks, no randomness."""
from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from . import activities as act
    from .models import TQ_AGENTS_GPU, TQ_AGENTS_LIGHT, TQ_BACKTEST, CaseInput, CaseResult, Decision

AGENT_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=2), backoff_coefficient=2.0,
                          non_retryable_error_types=["PolicyViolation", "SchemaFailure"])
FAST_RETRY = RetryPolicy(maximum_attempts=3, non_retryable_error_types=["SchemaFailure"])
NO_RETRY = RetryPolicy(maximum_attempts=1)


@workflow.defn
class CaseWorkflow:
    def __init__(self) -> None:
        self._input: CaseInput | None = None
        self._stage = "Received"
        self._rule_hash: str | None = None
        self._decision: Decision | None = None

    @workflow.run
    async def run(self, inp: CaseInput) -> CaseResult:
        self._input = inp
        cid = inp.circular_id

        await workflow.execute_activity(act.ingest, cid, task_queue=TQ_AGENTS_LIGHT,
                                        start_to_close_timeout=timedelta(minutes=5), retry_policy=FAST_RETRY)
        self._stage = "Ingested"

        applic = await workflow.execute_activity(act.check_applicability, cid, task_queue=TQ_AGENTS_GPU,
                                                 start_to_close_timeout=timedelta(minutes=10),
                                                 retry_policy=AGENT_RETRY)
        if not applic["applicable"]:
            self._stage = "NotApplicable"
            return CaseResult(case_id=inp.case_id, status="NotApplicable")
        self._stage = "ApplicabilityChecked"

        await workflow.execute_activity(act.extract_obligations, cid, task_queue=TQ_AGENTS_GPU,
                                        start_to_close_timeout=timedelta(minutes=15), retry_policy=AGENT_RETRY)
        self._stage = "ObligationsExtracted"
        await workflow.execute_activity(act.map_policies, cid, task_queue=TQ_AGENTS_GPU,
                                        start_to_close_timeout=timedelta(minutes=15), retry_policy=AGENT_RETRY)
        self._stage = "Mapped"
        rule = await workflow.execute_activity(act.author_rule, cid, task_queue=TQ_AGENTS_GPU,
                                               start_to_close_timeout=timedelta(minutes=20), retry_policy=AGENT_RETRY)
        self._stage = "Authored"
        self._rule_hash = await workflow.execute_activity(
            act.validate_rule_activity, rule, task_queue=TQ_AGENTS_LIGHT,
            start_to_close_timeout=timedelta(minutes=2), retry_policy=FAST_RETRY)
        self._stage = "Validated"
        bt = await workflow.execute_activity(act.backtest, rule, task_queue=TQ_BACKTEST,
                                             start_to_close_timeout=timedelta(minutes=30), retry_policy=NO_RETRY)
        self._stage = "Backtested"
        await workflow.execute_activity(act.build_evidence_pack, args=[inp.case_id, self._rule_hash, bt],
                                        task_queue=TQ_AGENTS_LIGHT, start_to_close_timeout=timedelta(minutes=2),
                                        retry_policy=FAST_RETRY)

        self._stage = "PendingApproval"
        await workflow.wait_condition(lambda: self._decision is not None)  # waits days or weeks, durably
        d = self._decision
        status = {"approve": "Approved", "reject": "Rejected", "changes": "ChangesRequested"}[d.decision]
        self._stage = status
        return CaseResult(case_id=inp.case_id, status=status, rule_hash=self._rule_hash, backtest=bt,
                          approver=d.approver)

    @workflow.update
    async def decide(self, d: Decision) -> str:
        self._decision = d
        return "accepted"

    @decide.validator
    def _validate_decide(self, d: Decision) -> None:
        # Rejected updates are not recorded in workflow history; the caller gets the error.
        if self._input is None or self._stage != "PendingApproval":
            raise ValueError(f"case is not awaiting approval (stage={self._stage})")
        if self._decision is not None:
            raise ValueError("a decision has already been recorded")
        if d.decision not in ("approve", "reject", "changes"):
            raise ValueError(f"unknown decision {d.decision!r}")
        if d.approver == self._input.requested_by:
            raise ValueError("maker-checker: the requester cannot decide their own case")
        if d.rule_hash != self._rule_hash:
            raise ValueError("decision references a different rule hash than the one awaiting approval")

    @workflow.query
    def status(self) -> dict:
        return {"stage": self._stage, "rule_hash": self._rule_hash}
