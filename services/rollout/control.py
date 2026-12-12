"""Human controls for a rollout (P8.3): halt, rollback, resume, abandon. One registry of `Signals` per case that the
controller (`core.run_rollout`) reads; under Temporal each action is a workflow signal instead. Resuming after an
automatic or human halt always needs a human caller (invariant 7): this class never resumes by itself."""
from __future__ import annotations

from dataclasses import dataclass, field

from services.contracts import errors

from .core import RolloutStatus, Signals

ACTIONS = ("halt", "rollback", "resume", "abandon")


@dataclass
class RolloutControl:
    signals: dict[str, Signals] = field(default_factory=dict)
    statuses: dict[str, RolloutStatus] = field(default_factory=dict)

    def attach(self, case_id: str, sig: Signals, st: RolloutStatus) -> None:
        self.signals[case_id], self.statuses[case_id] = sig, st

    def status(self, case_id: str) -> dict:
        st = self.statuses.get(case_id)
        if st is None:
            raise errors.NotFound(f"no rollout for case {case_id}")
        return {"stage": st.stage, "state": st.state, "breaches": list(st.breaches), "history": list(st.history)}

    def signal(self, case_id: str, action: str) -> dict:
        if action not in ACTIONS:
            raise errors.SchemaFailure(f"unknown rollout action {action!r}")
        sig, st = self.signals.get(case_id), self.statuses.get(case_id)
        if sig is None or st is None:
            raise errors.NotFound(f"no rollout for case {case_id}")
        if action in ("halt", "rollback") and st.state in ("completed", "abandoned"):
            raise errors.Conflict(f"rollout already {st.state}")
        if action in ("resume", "abandon") and st.state not in ("halted", "rolled_back"):
            raise errors.Conflict(f"nothing to {action}: rollout is {st.state}")
        setattr(sig, "halt" if action == "halt" else action, True)
        return self.status(case_id)
