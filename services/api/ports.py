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
    """Production: starts `CaseWorkflow`, queries `status`, calls the `decide` update, lists cases by workflow type.

    The API calls its port synchronously, the Temporal client is async: one background event loop owns the client and
    every call waits for its coroutine (bounded by `timeout_s`). Workflow failures become the contract errors the API
    already maps to HTTP statuses. NOT RUN here (no Temporal server in the web VM): see tests/integration/
    test_temporal_port.py (skips without a server) and docs/RUN_LOCAL.md."""

    def __init__(self, client, task_queue: str = "case-orchestration", timeout_s: float = 30.0):
        import asyncio
        import threading
        self.client, self.queue, self.timeout = client, task_queue, timeout_s
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="temporal-port", daemon=True)
        self._thread.start()

    @classmethod
    def connect(cls, address: str, namespace: str = "default", **kw) -> TemporalPort:  # pragma: no cover - needs server
        """The client is created ON the port's own event loop (a Temporal client belongs to the loop it was made in)."""
        from temporalio.client import Client
        port = cls(None, **kw)
        port.client = port._run(Client.connect(address, namespace=namespace))
        return port

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    def _run(self, coro):
        import asyncio
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(self.timeout)
        except TimeoutError:
            fut.cancel()
            raise errors.Conflict("workflow service did not answer in time; the outcome is unknown, check the case "
                                  "status before retrying") from None

    @staticmethod
    def _wid(case_id: str) -> str:
        return f"case-{case_id}"

    def start(self, case_id, circular_id, requested_by, source):
        from temporalio.common import WorkflowIDReusePolicy
        from temporalio.exceptions import WorkflowAlreadyStartedError

        from services.workflow.temporal.models import CaseInput
        from services.workflow.temporal.workflows import CaseWorkflow

        async def go():
            try:
                await self.client.start_workflow(
                    CaseWorkflow.run, CaseInput(case_id, circular_id, requested_by, source), id=self._wid(case_id),
                    task_queue=self.queue, id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
            except WorkflowAlreadyStartedError:
                raise errors.Conflict(f"case {case_id} already exists") from None
        self._run(go())

    def status(self, case_id):
        from temporalio.service import RPCError, RPCStatusCode

        from services.workflow.temporal.workflows import CaseWorkflow

        async def go():
            try:
                return await self.client.get_workflow_handle(self._wid(case_id)).query(CaseWorkflow.status)
            except RPCError as e:
                if e.status == RPCStatusCode.NOT_FOUND:
                    raise errors.NotFound(f"case {case_id}") from None
                raise
        st = self._run(go())
        # the workflow keeps the circular status as `circular_status`; every other port and the API say `status`
        return {**st, "stage": st["stage"], "status": st.get("status", st.get("circular_status"))}

    def list(self):
        async def go():
            out = []
            async for wf in self.client.list_workflows("WorkflowType = 'CaseWorkflow'", limit=100):
                out.append(wf.id.removeprefix("case-"))
            return out
        rows = []
        for cid in self._run(go()):
            try:
                st = self.status(cid)
            except errors.ContractError:
                continue
            rows.append({"case_id": cid, "stage": st["stage"], "circular_id": st.get("circular_id"),
                         "risk_tier": st.get("risk_tier"), "requested_by": st.get("requested_by")})
        return rows

    def check_decide(self, case_id, approver, rule_hash):
        st = self.status(case_id)
        if st["stage"] != "PendingApproval":
            raise errors.Conflict(f"case is not awaiting approval (stage={st['stage']})")
        if normalise_subject(approver) == normalise_subject(st.get("requested_by", "")):
            raise errors.PolicyViolation("maker-checker: the requester cannot decide their own case")
        if rule_hash != st.get("rule_hash"):
            raise errors.Conflict("decision references a different rule hash than the one awaiting approval")

    def decide(self, case_id, approver, decision, rule_hash, comment):
        from temporalio.client import WorkflowUpdateFailedError

        from services.workflow.temporal.models import Decision
        from services.workflow.temporal.workflows import CaseWorkflow

        async def go():
            h = self.client.get_workflow_handle(self._wid(case_id))
            try:
                return await h.execute_update(CaseWorkflow.decide, Decision(approver, decision, rule_hash, comment))
            except WorkflowUpdateFailedError as e:
                msg = str(e.cause) if e.cause else str(e)
                kind = errors.PolicyViolation if "maker-checker" in msg else errors.Conflict
                raise kind(msg[:300]) from None
        return self._run(go())
