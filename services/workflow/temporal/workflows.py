"""CaseWorkflow: one per circular. Temporal owns durability and time; the agents run inside activities as small
bounded loops (spec 7.2, D3). Workflow code is deterministic: no I/O, no clocks, no randomness. Activities are called
by their catalogue names (contracts 27.5) and exchange IDs and hashes only (P6.1)."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from .models import TQ_AGENTS_GPU, TQ_AGENTS_LIGHT, TQ_BACKTEST, CaseInput, CaseResult, Decision

# Model calls hit provider rate limits (Groq free tier: tokens per minute; the gateway reports a 429 as
# `all_providers_failed`). 3 attempts over ~6 s never outlast a one-minute window, so agent activities back off
# 15 s, 30 s, 60 s, then every 2 min, for up to 10 attempts. The gateway's response cache makes each retry resume
# where the last one stopped instead of repeating finished calls. Policy/schema/grounding failures stay final.
AGENT_RETRY = RetryPolicy(
    maximum_attempts=10,
    initial_interval=timedelta(seconds=15),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=2),
    non_retryable_error_types=["PolicyViolation", "SchemaFailure", "GroundingFailure"],
)
FAST_RETRY = RetryPolicy(maximum_attempts=3, non_retryable_error_types=["SchemaFailure"])
NO_RETRY = RetryPolicy(maximum_attempts=1)


@workflow.defn
class CaseWorkflow:
    def __init__(self) -> None:
        self._input: CaseInput | None = None
        self._stage = "Received"
        self._rule_hash: str | None = None
        self._decision: Decision | None = None
        self._data: dict = {}  # ids and hashes only, served by the `status` query to the API and the console

    async def _act(self, name: str, args: list, queue: str, minutes: int, retry: RetryPolicy):
        return await workflow.execute_activity(
            name, args=args, task_queue=queue, start_to_close_timeout=timedelta(minutes=minutes), retry_policy=retry
        )

    @workflow.run
    async def run(self, inp: CaseInput) -> CaseResult:
        self._input = inp
        cid, case = inp.circular_id, inp.case_id

        ing = await self._act(
            "ingest_circular", [case, inp.requested_by, inp.source, cid], TQ_AGENTS_LIGHT, 5, FAST_RETRY
        )
        self._stage = "Ingested"
        self._data.update(
            circular_id=cid, requested_by=inp.requested_by, circular_status=ing["status"], parent_ref=ing["parent_ref"]
        )
        app = await self._act(
            "check_applicability", [case, cid, ing["status"], ing["parent_ref"]], TQ_AGENTS_GPU, 10, AGENT_RETRY
        )
        self._data["applicability"] = app["verdict"]
        if app["verdict"] != "applies":
            self._stage = "NotApplicable" if app["verdict"] == "not_applies" else "NeedsHuman"
            return CaseResult(case_id=case, status=self._stage)
        self._stage = "ApplicabilityChecked"

        ex = await self._act("extract_obligations", [case, cid], TQ_AGENTS_GPU, 15, AGENT_RETRY)
        if not ex["obligation_ids"]:
            self._stage = "NoObligations"
            return CaseResult(case_id=case, status=self._stage)
        self._stage = "ObligationsExtracted"
        self._data["obligation_ids"] = ex["obligation_ids"]
        maps = await self._act("map_policies", [case, ex["obligation_ids"]], TQ_AGENTS_GPU, 15, AGENT_RETRY)
        self._stage = "Mapped"
        ref = await self._act("author_rule", [case, maps, ing["draftable"]], TQ_AGENTS_GPU, 20, AGENT_RETRY)
        if ref is None:
            self._stage = "NoRuleDrafted"
            return CaseResult(case_id=case, status=self._stage)
        self._stage = "Authored"
        val = await self._act("validate_rule", [case, ref], TQ_AGENTS_LIGHT, 2, FAST_RETRY)
        if not val["ok"]:
            self._stage = "RuleInvalid"
            return CaseResult(case_id=case, status=self._stage, rule_hash=ref["rule_hash"])
        self._rule_hash = ref["rule_hash"]
        self._data["rule"] = ref
        self._stage = "Validated"
        bt = await self._act("run_backtest", [case, ref], TQ_BACKTEST, 30, NO_RETRY)
        self._stage = "Backtested"
        pk = await self._act(
            "build_evidence_pack",
            [case, ref, bt["impact_id"], ex["critic"], ex["clarifications"]],
            TQ_AGENTS_LIGHT,
            2,
            FAST_RETRY,
        )
        self._data.update(impact_id=bt["impact_id"], pack_id=pk["pack_id"], risk_tier=pk.get("risk_tier"))

        self._stage = "PendingApproval"
        await workflow.wait_condition(lambda: self._decision is not None)  # waits days or weeks, durably
        d = self._decision
        status = {"approve": "Approved", "reject": "Rejected", "changes": "ChangesRequested"}[d.decision]
        self._stage = status
        return CaseResult(
            case_id=case,
            status=status,
            rule_hash=self._rule_hash,
            backtest=bt,
            approver=d.approver,
            pack_id=pk["pack_id"],
            impact_id=bt["impact_id"],
        )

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
        return {"stage": self._stage, "rule_hash": self._rule_hash, **self._data}
