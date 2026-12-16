"""The limits grid: what a drafted rule does just below, on and just above each of its limits (real evaluator)."""
import copy

from services.api.limits import limits_grid

RULE = {"dsl_version": "1.0", "id": "R-X", "version": 1, "status": "draft",
        "scope": {"currency": "INR", "timezone": "Asia/Kolkata"},
        "when": "txn.mandate == 'recurring' && txn.amount > 15000 && (is_null(txn.auth) || txn.auth != 'afa')",
        "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"}, "effective": {"from": "2026-12-16"},
        "rationale": "Recurring above INR 15,000 without AFA.",
        "provenance": {"circular": "C", "clause": "8(a)", "obligation": "OBL-1", "span_hash": "sha256:" + "a" * 64}}


def cell(g, amount, column):
    return g["cells"][g["rows"].index(amount)][[c["label"] for c in g["columns"]].index(column)]


def test_the_limit_flips_exactly_between_15000_and_15001_and_afa_never_alerts():
    g = limits_grid(RULE)
    assert g["supported"] and g["row_field"] == "txn.amount" and g["column_field"] == "txn.auth"
    assert g["rows"] == ["14999", "15000", "15001"] and g["held"] == {"txn.mandate": "recurring"}
    assert [cell(g, a, "missing (no value)") for a in g["rows"]] == [False, False, True]
    assert [cell(g, a, "(other value)") for a in g["rows"]] == [False, False, True]
    assert [cell(g, a, "afa") for a in g["rows"]] == [False, False, False]


def test_a_wrong_threshold_shows_up_as_a_different_flip_point():
    r = copy.deepcopy(RULE)
    r["when"] = r["when"].replace(">", ">=")            # at or above 15,000: the flip moves down one row
    g = limits_grid(r)
    assert [cell(g, a, "missing (no value)") for a in g["rows"]] == [False, True, True]


def test_two_limits_give_rows_around_each():
    r = copy.deepcopy(RULE)
    r["when"] = ("txn.mandate == 'recurring' && "
                 "(txn.purpose == 'mutual_fund' && txn.amount > 100000 || txn.amount > 15000)")
    g = limits_grid(r)
    assert g["rows"] == ["14999", "15000", "15001", "99999", "100000", "100001"]


def test_a_rule_that_counts_over_a_window_has_no_single_record_limit():
    r = copy.deepcopy(RULE)
    r["when"] = "txn.type == 'cash_deposit'"
    r["aggregate"] = {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                      "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"}
    g = limits_grid(r)
    assert g["supported"] is False and "time window" in g["reason"]


def test_a_rule_without_a_numeric_limit_still_gets_one_row():
    r = copy.deepcopy(RULE)
    r["when"] = "txn.mandate == 'recurring' && txn.auth != 'afa'"
    g = limits_grid(r)
    assert g["supported"] and g["rows"] == [None] and g["row_field"] is None
