"""Temporal activities over the real case steps (P6.1), registered under the catalogue names (contracts 27.5).

Arguments and results are IDs, hashes and small dicts. A worker process calls `configure(steps)` once at start with
its own components (registry, gateway client, snapshot store, ...). Contract errors that a retry cannot fix
(policy, schema, grounding) become NON-retryable application errors; others stay retryable.
"""
from __future__ import annotations

from temporalio import activity
from temporalio.exceptions import ApplicationError

from services.contracts import errors
from services.workflow.case_steps import CaseSteps

_STEPS: CaseSteps | None = None
_FATAL = (errors.PolicyViolation, errors.SchemaFailure, errors.GroundingFailure, errors.NotFound)


def configure(steps: CaseSteps | None) -> None:
    global _STEPS
    _STEPS = steps


def _steps() -> CaseSteps:
    if _STEPS is None:
        raise ApplicationError("worker not configured with case components", type="NotConfigured",
                               non_retryable=True)
    return _STEPS


def _call(fn, *args):
    try:
        return fn(*args)
    except _FATAL as e:
        raise ApplicationError(f"{type(e).__name__}: {str(e)[:300]}", type=type(e).__name__,
                               non_retryable=True) from None


@activity.defn(name="ingest_circular")
def ingest_circular(case_id: str, requested_by: str, source: str, circular_id: str) -> dict:
    return _call(_steps().ingest, case_id, requested_by, source, circular_id)


@activity.defn(name="check_applicability")
def check_applicability(case_id: str, circular_id: str, status: str, parent_ref: str | None) -> dict:
    return _call(_steps().check_applicability, case_id, circular_id, status, parent_ref)


@activity.defn(name="extract_obligations")
def extract_obligations(case_id: str, circular_id: str) -> dict:
    return _call(_steps().extract_obligations, case_id, circular_id)


@activity.defn(name="map_policies")
def map_policies(case_id: str, obligation_ids: list[str]) -> list[str]:
    return _call(_steps().map_policies, case_id, obligation_ids)


@activity.defn(name="author_rule")
def author_rule(case_id: str, mapping_ids: list[str], draftable: bool) -> dict | None:
    return _call(_steps().author_rule, case_id, mapping_ids, draftable)


@activity.defn(name="validate_rule")
def validate_rule(case_id: str, ref: dict) -> dict:
    return _call(_steps().validate_rule, case_id, ref)


@activity.defn(name="run_backtest")
def run_backtest(case_id: str, ref: dict) -> dict:
    return _call(_steps().run_backtest, case_id, ref)


@activity.defn(name="build_evidence_pack")
def build_evidence_pack(case_id: str, ref: dict, impact_id: str, critic: dict, clarifications: list[str]) -> dict:
    return _call(_steps().build_evidence_pack, case_id, ref, impact_id, critic, clarifications)


AGENT_ACTIVITIES = [check_applicability, extract_obligations, map_policies, author_rule]
LIGHT_ACTIVITIES = [ingest_circular, validate_rule, build_evidence_pack]
BACKTEST_ACTIVITIES = [run_backtest]
