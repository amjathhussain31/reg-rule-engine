"""Differential tests: SQL (DuckDB) vs the Python reference evaluator.

Acceptance (WP3): zero disagreements on >= 100,000 generated records plus fuzzing,
and proof that the harness CAN detect injected compiler bugs (mutation tests).
"""

import pytest

from data.generator import generate
from services.rules.dsl import compile_sql
from services.rules.dsl.compile_sql import compile_to_sql
from services.rules.dsl.differential import diff_rule, load_connection, run_sql
from services.rules.dsl.fuzz import Fuzzer
from services.rules.dsl.schema import validate_rule
from tests.helpers import make_rule

CURATED = [
    make_rule(),  # the design-document rule
    make_rule(when="txn.type == 'cash_deposit' && !(txn.channel == 'atm')", scope={}),  # NULL-sensitive negation
    make_rule(when="!is_null(txn.amount) && txn.amount * 2 >= 20000", aggregate=None),
    make_rule(aggregate={"fn": "count", "over": "1h", "window": "sliding", "group_by": ["customer_id"],
                         "op": ">=", "value": 3}, scope={}, when="txn.amount > 0"),
    make_rule(aggregate={"fn": "count_distinct", "field": "txn.channel", "over": "48h", "window": "sliding",
                         "group_by": ["customer_id"], "op": ">=", "value": 3}, scope={}, when="true"),
    make_rule(aggregate={"fn": "max", "field": "txn.amount", "over": "7d", "window": "sliding",
                         "group_by": ["customer.segment", "txn.country"], "op": ">", "value": "999999.99"},
              scope={}, when="txn.currency in ['INR', 'USD']"),
    make_rule(aggregate={"fn": "min", "field": "account.age_days", "over": "24h", "window": "sliding",
                         "group_by": ["account_id"], "op": "<=", "value": "30"}, scope={}, when="true"),
    make_rule(aggregate={"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                         "group_by": ["customer_id"], "op": "<", "value": "10000.00"}, scope={},
              when="txn.type != 'card'"),  # NULL sums must not satisfy '<'
    make_rule(when="upper(txn.type) == 'WIRE' || lower(customer.risk) == 'high'", aggregate=None, scope={}),
    make_rule(when="txn.amount between 9999.99 and 10000.01", aggregate=None, scope={"channels": ["atm", "branch"]}),
    make_rule(aggregate={"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                         "group_by": ["customer_id"], "op": ">=", "value": "1000000"}, scope={"currency": "USD"},
              when="txn.type == 'cash_deposit'"),
]
CURATED[-1]["effective"] = {"from": "2026-12-25", "to": "2027-01-05"}


@pytest.fixture(scope="module")
def big():
    recs = generate(100_000, seed=2027)
    return recs, load_connection(recs)


@pytest.mark.slow
@pytest.mark.parametrize("i", range(len(CURATED)))
def test_curated_rules_on_100k_records(big, i):
    recs, con = big
    c = validate_rule(CURATED[i])
    assert diff_rule(c, recs, con) == []
    fired = sum(run_sql(c, con).values())
    assert 0 < fired < len(recs), "a constant rule proves nothing; adjust the test rule"


@pytest.mark.slow
@pytest.mark.parametrize("seed", [11, 22, 33, 44])
def test_fuzzed_rules(seed):
    recs = generate(6000, seed=seed)
    con = load_connection(recs)
    fz = Fuzzer(seed)
    valid = nonconstant = 0
    for i in range(250):
        try:
            c = validate_rule(fz.rule(i))
        except ValueError:
            continue
        valid += 1
        mism = diff_rule(c, recs, con)
        assert mism == [], f"rule {c.rule.when!r} agg={c.rule.aggregate}: {mism[:3]}"
        f = sum(run_sql(c, con).values())
        nonconstant += 0 < f < len(recs)
    assert valid > 200 and nonconstant > 80, (valid, nonconstant)


# ---- mutation tests: the harness must catch deliberately broken compilers --------------------
@pytest.fixture(scope="module")
def mid():
    recs = generate(30_000, seed=5)
    return recs, load_connection(recs)


def test_harness_catches_three_valued_logic_bug(mid, monkeypatch):
    recs, con = mid
    c = validate_rule(CURATED[1])
    assert diff_rule(c, recs, con) == []
    original = compile_sql.expr_sql
    from services.rules.dsl import ast as A

    def no_coalesce(node):
        if isinstance(node, A.Cmp):  # BUG: raw SQL NULL semantics
            return f"({no_coalesce(node.left)} {compile_sql._SQL_CMP[node.op]} {no_coalesce(node.right)})"
        return original(node)

    monkeypatch.setattr(compile_sql, "expr_sql", no_coalesce)
    assert len(diff_rule(c, recs, con, sql=compile_to_sql(c))) > 0


def test_harness_catches_open_window_boundary(mid):
    recs, con = mid
    c = validate_rule(CURATED[0])
    good = compile_to_sql(c)
    assert "INTERVAL '86400 seconds'" in good
    assert len(diff_rule(c, recs, con, sql=good.replace("'86400 seconds'", "'86399 seconds'"))) > 0


def test_harness_catches_off_by_one_effective_date(mid):
    recs, con = mid
    c = validate_rule(CURATED[2])
    good = compile_to_sql(c)
    assert "ts >= TIMESTAMP" in good
    assert len(diff_rule(c, recs, con, sql=good.replace("ts >= TIMESTAMP", "ts > TIMESTAMP"))) > 0


def test_harness_catches_nulls_treated_as_zero_in_sum(mid):
    recs, con = mid
    c = validate_rule(CURATED[7])  # sum < 10000 : NULL sums must be false
    good = compile_to_sql(c)
    bad = good.replace("COALESCE((_agg < 10000), FALSE)", "(COALESCE(_agg, 0) < 10000)")
    assert bad != good
    assert len(diff_rule(c, recs, con, sql=bad)) > 0


def test_harness_catches_dropped_scope_filter(mid):
    recs, con = mid
    c = validate_rule(CURATED[0])
    bad = compile_to_sql(c).replace("COALESCE(txn_currency = 'INR', FALSE) AND ", "")
    assert len(diff_rule(c, recs, con, sql=bad)) > 0
