"""Rollout control over Temporal (P9.2 S2/S3): start `RolloutWorkflow`, read its status query, send the human signals
(halt, rollback, resume, abandon). Same interface as `control.RolloutControl` / `inline.InlineRollouts`, so the API does
not care which one it holds. A rollback of a rule that is already live (the rollout workflow has ended) starts
`RollbackWorkflow`. NOT RUN in the web VM (needs a Temporal server)."""
from __future__ import annotations

from services.contracts import errors

from .control import ACTIONS
from .workflow import RollbackInput, RolloutInput, RolloutWorkflow


class TemporalRolloutControl:
    def __init__(self, port):
        self.port = port                        # a TemporalPort: owns the client and the event loop
        self.specs: dict[str, dict] = {}

    @staticmethod
    def _wid(case_id: str) -> str:
        return f"rollout-{case_id}"

    def start(self, case_id: str, spec: dict) -> None:
        from temporalio.common import WorkflowIDReusePolicy
        from temporalio.exceptions import WorkflowAlreadyStartedError
        r = spec["rule"]
        inp = RolloutInput(case_id=case_id, rule_id=r["rule_id"], version=r["version"], rule_hash=r["rule_hash"],
                           engine=spec["engine"], receipt=None, plan=spec.get("plan"),
                           stage_tokens=spec["stage_tokens"], pack_id=spec["pack_id"],
                           expected_rate=spec["expected_rate"], approval_id=spec["approval_id"],
                           publish_ref=spec["publish_ref"])

        async def go():
            try:
                await self.port.client.start_workflow(
                    RolloutWorkflow.run, inp, id=self._wid(case_id), task_queue=self.port.queue,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
            except WorkflowAlreadyStartedError:
                raise errors.Conflict(f"rollout for case {case_id} already exists") from None
        self.port._run(go())
        self.specs[case_id] = spec

    def status(self, case_id: str) -> dict:
        from temporalio.client import WorkflowExecutionStatus
        from temporalio.service import RPCError, RPCStatusCode

        async def go():
            h = self.port.client.get_workflow_handle(self._wid(case_id))
            try:
                st = await h.query(RolloutWorkflow.status)
            except RPCError as e:
                if e.status == RPCStatusCode.NOT_FOUND:
                    raise errors.NotFound(f"no rollout for case {case_id}") from None
                raise
            if st["state"] == "completed":      # a later human rollback runs in its own workflow
                try:
                    d = await self.port.client.get_workflow_handle(f"rollback-{case_id}").describe()
                    if d.status == WorkflowExecutionStatus.COMPLETED:
                        st = {**st, "state": "rolled_back", "history": [*st["history"], "rolled_back"]}
                except RPCError:
                    pass
            return st
        return self.port._run(go())

    def signal(self, case_id: str, action: str) -> dict:
        if action not in ACTIONS:
            raise errors.SchemaFailure(f"unknown rollout action {action!r}")
        st = self.status(case_id)
        if action in ("halt", "rollback") and st["state"] in ("abandoned", "rolled_back") and action == "halt":
            raise errors.Conflict(f"rollout already {st['state']}")
        if action in ("resume", "abandon") and st["state"] not in ("halted", "rolled_back"):
            raise errors.Conflict(f"nothing to {action}: rollout is {st['state']}")
        if action == "rollback" and st["state"] == "completed":
            spec = self.specs.get(case_id)
            if spec is None or not st.get("receipt"):
                raise errors.Conflict("this process does not hold the approvals needed to roll back; use the console "
                                      "of the process that started the rollout")
            inp = RollbackInput(case_id=case_id, receipt=st["receipt"], approval_ref=spec["stage_tokens"]["shadow"])

            async def rb():
                from temporalio.common import WorkflowIDReusePolicy
                from temporalio.exceptions import WorkflowAlreadyStartedError

                from .workflow import RollbackWorkflow
                try:
                    await self.port.client.start_workflow(
                        RollbackWorkflow.run, inp, id=f"rollback-{case_id}", task_queue=self.port.queue,
                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
                except WorkflowAlreadyStartedError:
                    raise errors.Conflict("a rollback is already running or done") from None
            self.port._run(rb())
            return {**st, "state": "rolling_back"}
        if action == "rollback" and st["state"] in ("abandoned", "rolled_back", "halted"):
            raise errors.Conflict(f"rollout is {st['state']}: nothing live to roll back")
        sig = {"halt": RolloutWorkflow.halt, "rollback": RolloutWorkflow.rollback,
               "resume": RolloutWorkflow.resume, "abandon": RolloutWorkflow.abandon}[action]

        async def go():
            await self.port.client.get_workflow_handle(self._wid(case_id)).signal(sig)
        self.port._run(go())
        return st
