"""Rollout plans selectable by SERVER configuration (never by a request). `spec` is the production plan of spec 10
(`core.DEFAULT_PLAN`: shadow 24 h, canary 1/10/50 %, long dwell times, 25 % tolerance). `local` keeps the same stages
and the same 25 % tolerance but dwells for seconds, so a person can watch a rollout on a laptop."""
from __future__ import annotations

from services.contracts.models import RolloutPlan, RolloutStage

from .core import DEFAULT_PLAN

LOCAL_PLAN = RolloutPlan(stages=[
    RolloutStage(name="shadow", percent=0, min_dwell="30s", check_interval="10s"),
    RolloutStage(name="canary-1", percent=1, min_dwell="30s", check_interval="10s"),
    RolloutStage(name="canary-10", percent=10, min_dwell="30s", check_interval="10s"),
    RolloutStage(name="canary-50", percent=50, min_dwell="30s", check_interval="10s"),
    RolloutStage(name="live", percent=100, min_dwell="30s", check_interval="10s"),
], tolerances={"alert_rate_relative": "0.25"})


def plan_from_name(name: str) -> RolloutPlan:
    if name == "spec":
        return DEFAULT_PLAN
    if name == "local":
        return LOCAL_PLAN
    raise SystemExit(f"unknown ROLLOUT_PLAN {name!r} (use `spec` or `local`)")
