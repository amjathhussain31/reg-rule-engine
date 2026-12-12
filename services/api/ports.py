"""How the API reaches the case workflow (P6.2). `TemporalPort` is production; `InlinePort` runs the same case steps
synchronously with the same maker-checker rules (tests, demos without a Temporal server)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from services.contracts import errors
from services.contracts.registry_support import identity as normalise_subject
from services.workflow.case_steps import CaseSteps


class WorkflowPort(Protocol):
    def start(self, case_id: str, circular_id: str, requested_by: str, source: str) -> None: ...
    def status(self, case_id: str) -> dict: ...
    def decide(self, case_id: str, approver: str, decision: str, rule_hash: str, comment: str) -> str: ...


@dataclass
class _Case:
    requested_by: str
    stage: str = "Received"
    data: dict = field(default_factory=dict)


class InlinePort:
    """Runs the pipeline to PendingApproval at once; the same stages and checks as `CaseWorkflow`."""

    def __init__(self, steps: CaseSteps):
        self.steps, self.cases = steps, {}

    def start(self, case_id, circular_id, requested_by, source):
        if case_id in self.cases:
            raise errors.Conflict(f"case {case_id} already exists")
        c = self.cases[case_id] = _Case(requested_by)
        s = self.steps
        ing = s.ingest(case_id, requested_by, source, circular_id)
        c.data.update(circular_id=circular_id, status=ing["status"], parent_ref=ing["parent_ref"])
        app = s.check_applicability(case_id, circular_id, ing["status"], ing["parent_ref"])
        c.data["applicability"] = app["verdict"]
        if app["verdict"] != "applies":
            c.stage = "NotApplicable" if app["verdict"] == "not_applies" else "NeedsHuman"
            return
        ex = s.extract_obligations(case_id, circular_id)
        c.data["obligation_ids"] = ex["obligation_ids"]
        if not ex["obligation_ids"]:
            c.stage = "NoObligations"
            return
        maps = s.map_policies(case_id, ex["obligation_ids"])
        ref = s.author_rule(case_id, maps, ing["draftable"])
        if ref is None:
            c.stage = "NoRuleDrafted"
            return
        if not s.validate_rule(case_id, ref)["ok"]:
            c.stage = "RuleInvalid"
            return
        bt = s.run_backtest(case_id, ref)
        pk = s.build_evidence_pack(case_id, ref, bt["impact_id"], ex["critic"], ex["clarifications"])
        c.data.update(rule=ref, impact_id=bt["impact_id"], pack_id=pk["pack_id"], risk_tier=pk["risk_tier"])
        c.stage = "PendingApproval"

    def list(self):
        return [{"case_id": k, "stage": c.stage, "circular_id": c.data.get("circular_id"),
                 "risk_tier": c.data.get("risk_tier"), "requested_by": c.requested_by} for k, c in self.cases.items()]

    def status(self, case_id):
        c = self.cases.get(case_id)
        if c is None:
            raise errors.NotFound(f"case {case_id}")
        ref = c.data.get("rule")
        return {"stage": c.stage, "rule_hash": ref["rule_hash"] if ref else None, **c.data}

    def check_decide(self, case_id, approver, rule_hash):
        """The checks of `decide` without the state change, so the API can record the approval first."""
        c = self.cases.get(case_id)
        if c is None:
            raise errors.NotFound(f"case {case_id}")
        if c.stage != "PendingApproval":
            raise errors.Conflict(f"case is not awaiting approval (stage={c.stage})")
        if normalise_subject(approver) == normalise_subject(c.requested_by):
            raise errors.PolicyViolation("maker-checker: the requester cannot decide their own case")
        if rule_hash != c.data["rule"]["rule_hash"]:
            raise errors.Conflict("decision references a different rule hash than the one awaiting approval")

    def decide(self, case_id, approver, decision, rule_hash, comment):
        self.check_decide(case_id, approver, rule_hash)
        c = self.cases[case_id]
        c.stage = {"approve": "Approved", "reject": "Rejected", "changes": "ChangesRequested"}[decision]
        return "accepted"


class TemporalPort:
    """Production: starts `CaseWorkflow`, queries `status`, calls the `decide` update. Not run here (needs a server)."""

    def __init__(self, client, task_queue: str = "case-orchestration"):
        self.client, self.queue = client, task_queue

    async def start(self, case_id, circular_id, requested_by, source):  # pragma: no cover - needs Temporal
        from services.workflow.temporal.models import CaseInput
        from services.workflow.temporal.workflows import CaseWorkflow
        await self.client.start_workflow(CaseWorkflow.run, CaseInput(case_id, circular_id, requested_by, source),
                                         id=f"case-{case_id}", task_queue=self.queue)
