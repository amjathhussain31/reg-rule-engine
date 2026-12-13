"""Shared builders for tests."""
from __future__ import annotations

import copy
from datetime import datetime
from decimal import Decimal

from services.rules.dsl.differential import diff_rule, load_connection, run_sql
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.schema import validate_rule

BASE_RULE = {
    "dsl_version": "1.0", "id": "AML-CTR-001", "version": 3, "status": "draft",
    "scope": {"segments": ["retail", "sme"], "channels": ["branch", "atm"], "currency": "INR",
              "timezone": "Asia/Kolkata"},
    "when": "txn.type == 'cash_deposit'",
    "aggregate": {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                  "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"},
    "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"},
    "effective": {"from": "2027-01-01"},
    "rationale": "Cash deposits per customer over 24 hours at or above the threshold require reporting.",
    "provenance": {"circular": "CIR-2027-03", "clause": "4.2(b)", "obligation": "OBL-0142",
                   "span_hash": "sha256:abc"},
}


def make_rule(**overrides) -> dict:
    rule = copy.deepcopy(BASE_RULE)
    for k, v in overrides.items():
        if v is None:
            rule.pop(k, None)
        else:
            rule[k] = v
    return rule


def rec(i, ts, amount="0.00", cust="C1", **kw) -> dict:
    base = {
        "txn.id": f"t{i:03d}", "txn.ts": ts if isinstance(ts, datetime) else datetime.fromisoformat(ts),
        "txn.type": "cash_deposit", "txn.amount": None if amount is None else Decimal(amount),
        "txn.currency": "INR", "txn.channel": "branch", "txn.country": "IN",
        "customer_id": cust, "account_id": f"A{cust}", "customer.segment": "retail",
        "customer.risk": "low", "account.age_days": 100,
    }
    base.update({k.replace("__", "."): v for k, v in kw.items()})
    return base


def fires(rule_dict: dict, records: list[dict]) -> dict[str, bool]:
    """Evaluate with BOTH evaluators, assert they agree, return the result."""
    c = validate_rule(rule_dict)
    con = load_connection(records)
    sql_res, py_res = run_sql(c, con), evaluate_rule(c, records)
    assert sql_res == py_res, f"evaluators disagree: {diff_rule(c, records, con)}"
    return py_res


class StubGates:
    """Test double for `OpaGates.maker_checker` when no `opa` binary is installed: the same three rules as
    policies/opa/maker_checker.rego (approver role, not the requester, not the author). Tests that are ABOUT the policy
    use the real OpaGates (tests/unit/test_governance_opa.py, tests/integration/test_api.py)."""

    def maker_checker(self, case, actor, decision):
        norm = lambda x: x.lower().replace(" ", "")  # noqa: E731
        deny = []
        if "approver" not in actor["roles"]:
            deny.append("actor lacks the approver role")
        if norm(actor["id"]) in (norm(case["requested_by"]), norm(case["author"])):
            deny.append("requester or author cannot decide")
        if decision not in ("approve", "reject", "changes"):
            deny.append("unknown decision")
        return (not deny), deny


def default_gates():
    """The real Rego through `opa` when the binary is available (CI always has it), otherwise the stub."""
    from services.governance.gates import OpaGates, find_opa
    return OpaGates() if find_opa() else StubGates()
