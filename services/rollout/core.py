"""Rollout controller (P7.3, spec 8.4): shadow -> canary stages -> live, monitored, auto-halt, rollback, resume.

ONE async function holds the logic. `RolloutWorkflow` (Temporal) runs it with activities and durable timers; the tests
run it with fakes and a fake clock, so the logic that is tested is the logic that runs.

Rules:
- Before leaving shadow, and before every later stage, the governance gate must allow the target stage (OPA
  prod_gates: shadow completed, guardrails acknowledged, enough distinct approvers). A denial halts the rollout.
- Each stage dwells `min_dwell`, checking the monitor every `check_interval`. ANY breach -> halt -> rollback
  (`deactivate`, verified after each attempt: the live pointer must be back on the previous version), then wait for
  a human `resume` (retry from shadow) or `abandon`. No automatic resume (invariant 7).
- A human `halt` signal acts like a breach; `rollback` forces the rollback now.
- Saga: any unexpected failure after the first activation also rolls back.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta

from services.contracts.models import RolloutPlan, RolloutStage

_DUR = re.compile(r"^(\d+)(s|m|h|d)$")


def duration(text: str) -> timedelta:
    m = _DUR.match(text)
    if not m:
        raise ValueError(f"bad duration {text!r}")
    n, u = int(m.group(1)), m.group(2)
    return {"s": timedelta(seconds=n), "m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[u]


DEFAULT_PLAN = RolloutPlan(stages=[
    RolloutStage(name="shadow", percent=0, min_dwell="24h", check_interval="15m"),
    RolloutStage(name="canary-1", percent=1, min_dwell="6h", check_interval="10m"),
    RolloutStage(name="canary-10", percent=10, min_dwell="12h", check_interval="10m"),
    RolloutStage(name="canary-50", percent=50, min_dwell="24h", check_interval="15m"),
    RolloutStage(name="live", percent=100, min_dwell="1h", check_interval="15m"),
], tolerances={"alert_rate_relative": "0.25"})


@dataclass
class Signals:
    halt: bool = False
    rollback: bool = False
    resume: bool = False
    abandon: bool = False


@dataclass
class RolloutOps:
    """What the controller may do. In Temporal each is an activity (deploy queue for activate/deactivate)."""
    activate: Callable[[str, int], Awaitable[None]]           # (mode, percent)
    deactivate: Callable[[], Awaitable[bool]]                 # True when the pointer is verified back on the previous
    monitor: Callable[[str], Awaitable[dict]]                 # stage name -> {"healthy": bool, "breaches": [...]}
    gate: Callable[[str], Awaitable[dict]]                    # target stage -> {"allow": bool, "reasons": [...]}
    audit: Callable[[str, dict], Awaitable[None]]
    sleep: Callable[[timedelta], Awaitable[None]]
    wait_for: Callable[[Callable[[], bool]], Awaitable[None]]  # wait until a predicate on the signals is true


@dataclass
class RolloutStatus:
    stage: str = "pending"
    state: str = "running"          # running | halted | rolled_back | completed | abandoned
    breaches: list[str] = field(default_factory=list)
    history: list[str] = field(default_factory=list)


MAX_ROLLBACK_ATTEMPTS = 3


async def run_rollout(plan: RolloutPlan, ops: RolloutOps, sig: Signals, st: RolloutStatus) -> RolloutStatus:
    while True:
        outcome = await _attempt(plan, ops, sig, st)
        if outcome == "completed":
            st.state = "completed"
            await ops.audit("deploy.activated", {"stage": "live", "state": "completed"})
            return st
        # halted and rolled back: a HUMAN decides (invariant 7)
        sig.resume = sig.abandon = False
        await ops.wait_for(lambda: sig.resume or sig.abandon)
        if sig.abandon:
            st.state = "abandoned"
            st.history.append("abandoned")
            return st
        st.history.append("resumed")
        sig.halt = sig.rollback = False
        st.state, st.breaches = "running", []


async def _attempt(plan: RolloutPlan, ops: RolloutOps, sig: Signals, st: RolloutStatus) -> str:
    activated = False
    try:
        for stage in plan.stages:
            if stage.name != "shadow":
                g = await ops.gate(stage.name)
                if not g.get("allow"):
                    return await _halt(ops, sig, st, [f"gate denied {stage.name}: " + "; ".join(g.get("reasons", []))],
                                       activated)
            mode = "shadow" if stage.name == "shadow" else ("live" if stage.percent == 100 else "canary")
            await ops.activate(mode, stage.percent)
            activated = True
            st.stage = stage.name
            st.history.append(stage.name)
            await ops.audit(f"stage.rollout_{stage.name.replace('-', '_')}", {"percent": stage.percent})
            waited, dwell, step = timedelta(0), duration(stage.min_dwell), duration(stage.check_interval)
            while waited < dwell:
                await ops.sleep(step)
                waited += step
                if sig.halt or sig.rollback:
                    return await _halt(ops, sig, st, ["human halt" if sig.halt else "human rollback"], activated)
                m = await ops.monitor(stage.name)
                if not m.get("healthy", False):
                    return await _halt(ops, sig, st, list(m.get("breaches") or ["monitor unhealthy"]), activated)
        return "completed"
    except Exception:  # saga: anything unexpected after activation is compensated, then re-raised
        if activated:
            await _rollback(ops, st)
        raise


async def _halt(ops: RolloutOps, sig: Signals, st: RolloutStatus, breaches: list[str], activated: bool) -> str:
    st.state, st.breaches = "halted", breaches
    await ops.audit("deploy.halted", {"stage": st.stage, "breaches_count": len(breaches)})
    if activated:
        await _rollback(ops, st)
    return "halted"


async def _rollback(ops: RolloutOps, st: RolloutStatus) -> None:
    for _ in range(MAX_ROLLBACK_ATTEMPTS):
        if await ops.deactivate():
            st.state = "rolled_back"
            st.history.append("rolled_back")
            await ops.audit("deploy.rolled_back", {"stage": st.stage})
            return
    st.state = "halted"
    st.history.append("rollback_unverified")
    await ops.audit("deploy.halted", {"stage": st.stage, "rollback_verified": False})
