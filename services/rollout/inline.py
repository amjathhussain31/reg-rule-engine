"""Rollouts without a Temporal server: the SAME controller (`core.run_rollout`) and the SAME activity functions that
`RolloutWorkflow` calls, run on a background event loop in this process. Used by `make demo-inline` and by tests; the
Temporal path is `temporal_control.TemporalRolloutControl`. Virtual time: `sleep` does not wait (a 24 h dwell takes
microseconds), optionally `step_delay` seconds of real time per check so a person can watch the stages go by.
"""
from __future__ import annotations

import asyncio
import threading

from services.contracts import errors
from services.contracts.models import Receipt, RolloutPlan

from . import activities as act
from .control import RolloutControl
from .core import DEFAULT_PLAN, RolloutOps, RolloutStatus, Signals, run_rollout


class InlineRollouts(RolloutControl):
    """`deploy` is the DeploymentService (the only code that reaches engines; here in the same process on purpose)."""

    def __init__(self, deploy, step_delay: float = 0.0):
        super().__init__()
        self.deploy, self.step_delay = deploy, step_delay
        self.specs: dict[str, dict] = {}
        self.receipts: dict[str, dict] = {}
        self.errors: dict[str, str] = {}
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="inline-rollouts", daemon=True).start()

    def start(self, case_id: str, spec: dict) -> None:
        if case_id in self.specs:
            raise errors.Conflict(f"rollout for case {case_id} already exists")
        self.specs[case_id] = spec
        sig, st = Signals(), RolloutStatus()
        self.attach(case_id, sig, st)
        asyncio.run_coroutine_threadsafe(self._run(case_id, spec, sig, st), self._loop)

    async def _run(self, case_id: str, spec: dict, sig: Signals, st: RolloutStatus) -> None:
        tokens, h = spec["stage_tokens"], spec["rule"]["rule_hash"]
        try:
            pub = self.deploy.publish(case_id, spec["rule"], spec["approval_id"], spec["publish_ref"], spec["engine"])
            receipt = Receipt.model_validate(pub["receipt"])
            self.receipts[case_id] = pub["receipt"]

            async def sleep(_d):
                await asyncio.sleep(self.step_delay)

            async def wait_for(pred):
                while not pred():
                    await asyncio.sleep(0.02)

            async def call(fn, *a):
                return fn(*a)

            ops = RolloutOps(
                activate=lambda mode, pct: call(self.deploy.activate, receipt, mode, pct, tokens.get(mode, "")),
                deactivate=lambda: call(self.deploy.deactivate, receipt, tokens.get("shadow", "")),
                monitor=lambda stage: call(act.monitor_check.__wrapped__ if hasattr(act.monitor_check, "__wrapped__")
                                           else act.monitor_check, case_id, h, stage, spec["expected_rate"]),
                gate=lambda stage: call(act.evaluate_gates, case_id, h, stage, list(st.history), spec["pack_id"]),
                audit=lambda action, detail: call(act.record_rollout_audit, case_id, action, detail),
                sleep=sleep, wait_for=wait_for)
            plan = RolloutPlan.model_validate(spec["plan"]) if spec.get("plan") else DEFAULT_PLAN
            await run_rollout(plan, ops, sig, st)
        except Exception as e:  # noqa: BLE001 - surfaced through status; the saga inside run_rollout already rolled back
            self.errors[case_id] = f"{type(e).__name__}: {str(e)[:200]}"
            st.state = "failed"

    def status(self, case_id: str) -> dict:
        out = super().status(case_id)
        out["error"] = self.errors.get(case_id)
        out["receipt"] = self.receipts.get(case_id)
        return out

    def signal(self, case_id: str, action: str) -> dict:
        st = self.statuses.get(case_id)
        if action == "rollback" and st is not None and st.state == "completed":
            return self._rollback_live(case_id, st)
        return super().signal(case_id, action)

    def _rollback_live(self, case_id: str, st: RolloutStatus) -> dict:
        """Human rollback of a rule that is already live: a verified pointer flip (invariant 6), audited."""
        spec = self.specs[case_id]
        receipt = Receipt.model_validate(self.receipts[case_id])
        if not self.deploy.deactivate(receipt, spec["stage_tokens"]["shadow"]):
            st.history.append("rollback_unverified")
            raise errors.Conflict("rollback could not be verified; treat as an incident")
        st.state = "rolled_back"
        st.history.append("rolled_back")
        act.record_rollout_audit(case_id, "deploy.rolled_back", {"requested_by_human": True})
        return self.status(case_id)
