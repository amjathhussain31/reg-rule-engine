"""The demo snapshot and the traffic feed must look like a bank's traffic, not like a fuzzer's (item 1, 2026-12-16)."""
from decimal import Decimal

from data.generator import generate
from data.realistic import generate_realistic

N = 6000


def _rate(records, scoped):
    def hit(r):
        a = r["txn.amount"]
        return (r["txn.currency"] == "INR" and a is not None and a > Decimal(15000) and r["txn.auth"] != "afa"
                and (not scoped or r["txn.mandate"] == "recurring"))
    return sum(map(hit, records)) / len(records)


def test_the_fuzzer_data_makes_the_clause_8a_rule_fire_on_a_third_of_all_rows_and_the_realistic_data_does_not():
    assert _rate(generate(N, seed=3), scoped=False) > 0.30          # why the first real rule showed 41.93 %
    real = generate_realistic(N, seed=3)
    assert 0.002 < _rate(real, scoped=True) < 0.02                  # recurring, above 15,000, no AFA: under 2 %
    assert _rate(real, scoped=False) < 0.03                         # even the over-broad rule stays plausible


def test_realistic_data_is_deterministic_has_the_same_shape_and_valid_values():
    a, b = generate_realistic(500, seed=7), generate_realistic(500, seed=7)
    assert a == b and a != generate_realistic(500, seed=8)
    assert set(a[0]) == set(generate(500, seed=7)[0])               # same record shape as the fuzzer
    assert {r["txn.auth"] for r in a} <= {"afa", "none", None}
    assert {r["txn.mandate"] for r in a} <= {"recurring", "none", None}
    assert all(r["txn.amount"] is None or r["txn.amount"] >= 1 for r in a)
    share = sum(r["txn.mandate"] == "recurring" for r in generate_realistic(N, seed=1)) / N
    assert 0.10 < share < 0.20
