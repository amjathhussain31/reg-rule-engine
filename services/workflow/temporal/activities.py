"""Activities. Sync functions run in a thread pool. Agent steps are STUBS until WP7; validation and
backtest call the real DSL, compiler and DuckDB code."""
from __future__ import annotations

import copy

from temporalio import activity
from temporalio.exceptions import ApplicationError

from data.generator import generate
from services.rules.dsl.canonical import rule_hash
from services.rules.dsl.differential import diff_rule, load_connection, run_sql
from services.rules.dsl.schema import validate_rule

# The stub author returns this rule. Real authoring (LLM + compiler feedback) arrives in WP7.
STUB_RULE = {
    "dsl_version": "1.0", "id": "AML-CTR-001", "version": 1, "status": "draft",
    "scope": {"segments": ["retail", "sme"], "channels": ["branch", "atm"], "currency": "INR"},
    "when": "txn.type == 'cash_deposit'",
    "aggregate": {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                  "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"},
    "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"},
    "effective": {"from": "2027-01-01"},
    "rationale": "Stub rule used until the authoring agent exists.",
    "provenance": {"circular": "STUB", "clause": "0", "obligation": "OBL-STUB", "span_hash": "sha256:stub"},
}


@activity.defn
def ingest(circular_id: str) -> dict:
    return {"circular_id": circular_id, "clauses": 1, "content_hash": "sha256:" + "0" * 64}


@activity.defn
def check_applicability(circular_id: str) -> dict:
    # Stub: circulars whose id starts with NA- do not apply to the bank profile.
    return {"applicable": not circular_id.startswith("NA-"), "reasons": ["stub"]}


@activity.defn
def extract_obligations(circular_id: str) -> dict:
    return {"obligations": ["OBL-STUB"], "grounded": True}


@activity.defn
def map_policies(circular_id: str) -> dict:
    return {"mappings": [{"obligation": "OBL-STUB", "verdict": "GAP"}]}


@activity.defn
def author_rule(circular_id: str) -> dict:
    return copy.deepcopy(STUB_RULE)


@activity.defn
def validate_rule_activity(rule: dict) -> str:
    """Real validation. A rule that fails is a NON-retryable error: retrying cannot fix it."""
    try:
        return rule_hash(validate_rule(rule))
    except ValueError as e:  # pydantic.ValidationError subclasses ValueError
        raise ApplicationError(f"rule failed validation: {e}", type="SchemaFailure", non_retryable=True) from e


@activity.defn
def backtest(rule: dict, n_records: int = 5000, seed: int = 1) -> dict:
    """Real backtest on synthetic data, with a differential self-check of the two evaluators."""
    compiled = validate_rule(rule)
    records = generate(n_records, seed=seed)
    con = load_connection(records)
    mismatches = diff_rule(compiled, records, con)
    if mismatches:
        raise ApplicationError(f"evaluators disagree on {len(mismatches)} rows", type="EvaluatorMismatch",
                               non_retryable=True)
    fires = sum(run_sql(compiled, con).values())
    return {"rule_hash": rule_hash(compiled), "records": n_records, "fires": fires,
            "fire_rate": round(fires / n_records, 6), "evaluators_agree": True}


@activity.defn
def build_evidence_pack(case_id: str, rule_hash_value: str, backtest_result: dict) -> dict:
    return {"case_id": case_id, "rule_hash": rule_hash_value, "backtest": backtest_result, "pack_id": f"pack-{case_id}"}


AGENT_ACTIVITIES = [check_applicability, extract_obligations, map_policies, author_rule]
LIGHT_ACTIVITIES = [ingest, validate_rule_activity, build_evidence_pack]
BACKTEST_ACTIVITIES = [backtest]
