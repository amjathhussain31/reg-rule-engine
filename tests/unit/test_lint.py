"""P2.1 linter: every check has positive (flagged) and negative (not flagged) tests, including the soundness traps."""
from __future__ import annotations

import pytest

from services.rules.dsl.schema import validate_rule
from services.rules.lint import (
    ALWAYS_TRUE_AGGREGATE,
    ALWAYS_TRUE_CONDITION,
    DUPLICATE_RULE,
    OVERLAP,
    SHADOWED,
    UNBOUNDED_WINDOW,
    UNREACHABLE_AGGREGATE,
    UNREACHABLE_CONDITION,
    Dom,
    lint_against,
    lint_rule,
)
from services.rules.service import LocalRuleService
from tests.helpers import make_rule


def comp(when="txn.amount > 5", rid="AML-CTR-001", agg=None, scope=None, **kw):
    scope = {} if scope is None else scope
    return validate_rule(make_rule(id=rid, when=when, aggregate=agg, scope=scope, **kw))


def act(queue, severity):
    return {"type": "raise_alert", "queue": queue, "severity": severity}


def codes(diags):
    return sorted(d.code for d in diags)


# ---- unreachable ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("when", [
    "txn.amount > 5 && txn.amount < 3",
    "txn.amount > 5 && txn.amount <= 5",
    "txn.amount >= 5 && txn.amount < 5",
    "txn.type == 'a' && txn.type == 'b'",
    "txn.type == 'a' && txn.type != 'a'",
    "txn.type in ['a', 'b'] && txn.type == 'c'",
    "txn.amount between 10 and 5",
    "txn.amount == 5 && txn.amount > 6",
    "txn.amount == 5 && txn.amount != 5",
    "txn.amount > 5 && 3 > txn.amount",  # literal on the left
    "false",
    "txn.amount > 1 && false",
    "1 == 2",
    "(txn.amount > 5 && txn.amount < 3) || (txn.type == 'a' && txn.type == 'b')",
    "txn.amount > 0 && (txn.amount > 5 && txn.amount < 3)",
])
def test_unreachable_conditions_are_flagged_as_errors(when):
    found = lint_rule(comp(when))
    assert UNREACHABLE_CONDITION in codes(found), when
    assert [d.severity for d in found if d.code == UNREACHABLE_CONDITION] == ["error"]


@pytest.mark.parametrize("when", [
    "txn.amount > 5 && txn.amount < 9",
    "txn.amount >= 5 && txn.amount <= 5",  # exactly one value
    "txn.amount > 5 && txn.amount < 5.0001",  # room between two bounds: not reported (no false alarm)
    "txn.type == 'a' && txn.type != 'b'",
    "txn.type in ['a', 'b'] && txn.type != 'a'",
    "txn.amount > 5 || txn.amount < 3",
    "txn.amount > 5 && txn.country == 'IN'",
    "(txn.amount > 5 && txn.amount < 3) || txn.type == 'a'",  # one live alternative
    "txn.amount between 5 and 10",
    "txn.amount between 5 and 5",
])
def test_reachable_conditions_are_not_flagged(when):
    assert UNREACHABLE_CONDITION not in codes(lint_rule(comp(when))), when


def test_negation_is_never_used_to_claim_unreachable():
    # `!(x > 5)` is TRUE for a NULL amount, so both tests can hold together (two-valued logic, spec 6.5)
    found = lint_rule(comp("!(txn.amount > 5) && !(txn.amount <= 5)"))
    assert UNREACHABLE_CONDITION not in codes(found)


def test_condition_outside_the_rules_own_scope_is_unreachable():
    c = comp("customer.segment == 'corporate'", scope={"segments": ["retail", "sme"]})
    assert UNREACHABLE_CONDITION in codes(lint_rule(c))
    ok = comp("customer.segment == 'sme'", scope={"segments": ["retail", "sme"]})
    assert UNREACHABLE_CONDITION not in codes(lint_rule(ok))
    cur = comp("txn.currency == 'USD'", scope={"currency": "INR"})
    assert UNREACHABLE_CONDITION in codes(lint_rule(cur))


def test_unreachable_aggregate_count_below_zero_and_tautology():
    agg = {"fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": "<", "value": 0}
    assert UNREACHABLE_AGGREGATE in codes(lint_rule(comp(agg=agg)))
    agg2 = dict(agg, op=">=", value=0)
    assert ALWAYS_TRUE_AGGREGATE in codes(lint_rule(comp(agg=agg2)))
    agg3 = dict(agg, op=">=", value=3)
    found = codes(lint_rule(comp(agg=agg3)))
    assert UNREACHABLE_AGGREGATE not in found and ALWAYS_TRUE_AGGREGATE not in found
    # a sum may well be negative: only counts are judged
    agg4 = {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding", "group_by": ["customer_id"],
            "op": "<", "value": "0"}
    assert UNREACHABLE_AGGREGATE not in codes(lint_rule(comp(agg=agg4)))


def test_always_true_condition_is_a_warning_only_when_nothing_restricts_the_rule():
    f = lint_rule(comp("true", scope={}))
    assert [d.severity for d in f if d.code == ALWAYS_TRUE_CONDITION] == ["warning"]
    assert ALWAYS_TRUE_CONDITION not in codes(lint_rule(comp("true", scope={"currency": "INR"})))
    assert ALWAYS_TRUE_CONDITION not in codes(lint_rule(comp("txn.amount > 1")))


# ---- window -----------------------------------------------------------------------------------------------------
def test_long_windows_are_flagged_and_short_ones_are_not():
    def agg(over):
        return {"fn": "count", "over": over, "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": 3}
    assert UNBOUNDED_WINDOW in codes(lint_rule(comp(agg=agg("90d"))))
    assert UNBOUNDED_WINDOW in codes(lint_rule(comp(agg=agg("30d"))))
    assert UNBOUNDED_WINDOW not in codes(lint_rule(comp(agg=agg("29d"))))
    assert UNBOUNDED_WINDOW not in codes(lint_rule(comp(agg=agg("24h"))))
    assert UNBOUNDED_WINDOW not in codes(lint_rule(comp()))


# ---- shadowing and overlap ----------------------------------------------------------------------------------------
def test_a_narrower_rule_is_shadowed_by_a_wider_one_on_the_same_queue():
    wide = comp("txn.amount > 5", rid="AML-CTR-002")
    narrow = comp("txn.amount > 9 && txn.type == 'cash_deposit'")
    assert codes(lint_against(narrow, [wide])) == [SHADOWED]
    # the wider rule is not shadowed by the narrower one; it overlaps it
    assert codes(lint_against(wide, [narrow])) == [OVERLAP]


def test_shadowing_needs_same_queue_period_and_enough_severity():
    narrow = comp("txn.amount > 9")
    other_queue = comp("txn.amount > 5", rid="AML-CTR-003", action=act("OTHER", "medium"))
    assert lint_against(narrow, [other_queue]) == []
    weaker = comp("txn.amount > 5", rid="AML-CTR-004", action=act("CTR", "low"))
    assert SHADOWED not in codes(lint_against(narrow, [weaker]))  # the narrow rule raises a higher severity
    assert OVERLAP in codes(lint_against(narrow, [weaker]))
    later = comp("txn.amount > 5", rid="AML-CTR-005", effective={"from": "2030-01-01"})
    assert SHADOWED not in codes(lint_against(narrow, [later]))  # the wide rule starts too late to shadow
    ended = comp("txn.amount > 5", rid="AML-CTR-006", effective={"from": "2020-01-01", "to": "2026-01-01"})
    assert lint_against(narrow, [ended]) == []  # periods do not meet: no finding at all


def test_disjoint_rules_do_not_overlap():
    a = comp("txn.amount > 5 && txn.amount < 10")
    b = comp("txn.amount > 20", rid="AML-CTR-002")
    assert lint_against(a, [b]) == []
    c = comp("txn.type == 'wire'", rid="AML-CTR-003")
    d = comp("txn.type == 'cash_deposit'")
    assert lint_against(d, [c]) == []


def test_rules_that_cannot_be_compared_safely_give_no_finding():
    wide = comp("txn.amount > 5", rid="AML-CTR-002")
    with_or = comp("txn.amount > 9 || txn.type == 'x'")  # inexact: not claimed
    assert lint_against(with_or, [wide]) == []
    assert lint_against(wide, [with_or]) == []
    inexact_wide = comp("txn.amount > 5 || txn.type == 'x'", rid="AML-CTR-003")  # B inexact: cannot prove containment
    assert lint_against(comp("txn.amount > 9"), [inexact_wide]) == []
    agg = {"fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": 3}
    with_agg = comp("txn.amount > 5", rid="AML-CTR-004", agg=agg)
    assert lint_against(comp("txn.amount > 9"), [with_agg]) == []  # sums over different rows: not comparable


def test_identical_aggregate_rules_are_duplicates_but_different_ones_are_not():
    agg = {"fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": 3}
    a = comp("txn.amount > 5", agg=agg)
    b = comp("txn.amount > 5", rid="AML-CTR-002", agg=agg, scope={})
    assert codes(lint_against(a, [b])) == [DUPLICATE_RULE]
    c = comp("txn.amount > 5", rid="AML-CTR-003", agg=dict(agg, value=4))
    assert lint_against(a, [c]) == []
    d = comp("txn.amount > 6", rid="AML-CTR-004", agg=agg)
    assert lint_against(a, [d]) == []


def test_other_versions_of_the_same_rule_and_retired_rules_are_skipped():
    a = comp("txn.amount > 9")
    same_id = comp("txn.amount > 5", rid="AML-CTR-001", version=2)
    assert lint_against(a, [same_id]) == []
    retired = comp("txn.amount > 5", rid="AML-CTR-002", status="retired")
    assert lint_against(a, [retired]) == []


def test_scope_counts_in_shadowing():
    wide = comp("txn.amount > 5", rid="AML-CTR-002", scope={"segments": ["retail"]})
    narrow = comp("txn.amount > 9", scope={"segments": ["retail", "sme"]})  # wider scope: not contained
    assert SHADOWED not in codes(lint_against(narrow, [wide]))
    assert OVERLAP in codes(lint_against(narrow, [wide]))
    inside = comp("txn.amount > 9", scope={"segments": ["retail"]})
    assert SHADOWED in codes(lint_against(inside, [wide]))


# ---- Dom (the building block) ---------------------------------------------------------------------------------------
def test_dom_subset_and_emptiness():
    from decimal import Decimal as D
    a, b = Dom(), Dom()
    a.add_lo(D(5), False)
    b.add_lo(D(3), True)
    assert a.subset_of(b) and not b.subset_of(a)
    c = Dom()
    c.add_lo(D(5), True)
    assert not c.subset_of(a)  # >= 5 is not inside > 5
    assert a.subset_of(c)
    e = Dom()
    e.add_eq([D(1), D(2)])
    assert e.subset_of(b) is False and e.subset_of(Dom())
    x = Dom()
    x.add_cmp("!=", D(7))
    assert not Dom().subset_of(x)  # anything is not inside "anything but 7"
    assert a.subset_of(x) is False  # 7 is above 5 but excluded by x, so "> 5" is not inside "anything but 7"
    y = a.copy()
    y.add_cmp("!=", D(7))
    assert y.subset_of(x) is True


def test_the_stricter_of_two_bounds_wins_in_either_order():
    wide = comp("txn.amount > 5", rid="AML-CTR-002")
    for when in ("txn.amount >= 5 && txn.amount > 5", "txn.amount > 5 && txn.amount >= 5"):
        assert SHADOWED in codes(lint_against(comp(when), [wide])), when
    wide_inc = comp("txn.amount >= 5", rid="AML-CTR-003")
    assert SHADOWED in codes(lint_against(comp("txn.amount > 5"), [wide_inc]))
    assert SHADOWED not in codes(lint_against(comp("txn.amount >= 5"), [wide]))
    below = comp("txn.amount < 5", rid="AML-CTR-004")
    assert SHADOWED not in codes(lint_against(comp("txn.amount <= 5"), [below]))
    assert SHADOWED in codes(lint_against(comp("txn.amount < 5"), [comp("txn.amount <= 5", rid="AML-CTR-005")]))


def test_dom_bounds_exclude_their_own_value():
    from decimal import Decimal as D
    d = Dom()
    d.add_lo(D(5), False)
    d.add_hi(D(9), False)
    assert not d.contains(D(5)) and not d.contains(D(9)) and d.contains(D(6))
    d2 = Dom()
    d2.add_lo(D(5), True)
    d2.add_hi(D(9), True)
    assert d2.contains(D(5)) and d2.contains(D(9)) and not d2.contains(D("9.01"))


# ---- through the service -------------------------------------------------------------------------------------------
def test_validate_blocks_unreachable_rules_but_not_warnings():
    svc = LocalRuleService()
    bad = svc.validate(make_rule(when="txn.amount > 5 && txn.amount < 3"))
    assert bad.ok is False and bad.rule_hash is not None
    assert UNREACHABLE_CONDITION in codes(bad.lint)
    warn = svc.validate(make_rule(when="true", scope={}))
    assert warn.ok is True and ALWAYS_TRUE_CONDITION in codes(warn.lint)
    clean = svc.validate(make_rule())
    assert clean.ok is True and clean.lint == [] and clean.rule_hash.startswith("sha256:")


def test_validate_reports_schema_and_expression_errors_without_raising():
    svc = LocalRuleService()
    r = svc.validate(make_rule(when="txn.nope > 1"))
    assert r.ok is False and r.rule_hash is None and r.diagnostics[0].severity == "error"
    r2 = svc.validate({"dsl_version": "1.0"})
    assert r2.ok is False and r2.diagnostics and r2.diagnostics[0].code == "SCHEMA_INVALID"


def test_validate_uses_existing_rules_for_overlap():
    wide = comp("txn.amount > 5", rid="AML-CTR-002")
    r = LocalRuleService([wide]).validate(make_rule(when="txn.amount > 9", aggregate=None))
    assert r.ok is True and SHADOWED in codes(r.lint)


# ---- soundness against the real evaluator ----------------------------------------------------------------------------
def _random_when(rng) -> str:
    """A conjunction (sometimes with an 'or' or a '!') of simple tests, so contradictions and containment occur."""
    amounts = ["0", "50", "100", "500", "1000", "9999", "50000", "999999.99", "1000000"]
    strs = {"txn.type": ["cash_deposit", "wire", "card", "cash_withdrawal"], "txn.channel": ["branch", "atm", "online"],
            "customer.segment": ["retail", "sme", "corporate"]}
    atoms = []
    for _ in range(rng.randint(1, 3)):
        k = rng.random()
        if k < 0.4:
            atoms.append(f"txn.amount {rng.choice(['>', '>=', '<', '<=', '==', '!='])} {rng.choice(amounts)}")
        elif k < 0.5:
            lo, hi = sorted(rng.sample(amounts, 2), key=float)
            atoms.append(f"txn.amount between {lo} and {hi}")
        elif k < 0.65:
            atoms.append(f"{rng.choice(amounts)} {rng.choice(['>', '<=', '=='])} txn.amount")
        else:
            f = rng.choice(list(strs))
            if rng.random() < 0.5:
                atoms.append(f"{f} {rng.choice(['==', '!='])} '{rng.choice(strs[f])}'")
            else:
                items = ", ".join(f"'{v}'" for v in rng.sample(strs[f], rng.randint(1, 3)))
                atoms.append(f"{f} in [{items}]")
    if rng.random() < 0.15:
        atoms[0] = f"!({atoms[0]})"
    if rng.random() < 0.15 and len(atoms) > 1:
        atoms = [f"({atoms[0]} || {atoms[1]})", *atoms[2:]]
    return " && ".join(atoms)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_lint_claims_hold_on_generated_data(seed):
    """Unreachable => never fires; shadowed => fires only where the other rule fires. Checked with the real
    Python evaluator on generated records that contain NULLs and edge values."""
    import random

    from data.generator import generate
    from services.rules.dsl.evaluate import evaluate_rule

    rng = random.Random(seed)
    recs = generate(3000, seed=seed)
    rules = []
    for i in range(160):
        try:
            rules.append(comp(_random_when(rng), rid=f"AML-FZ-{i:03d}",
                              effective={"from": "2026-01-01"}))
        except ValueError:
            continue
    fires = {c.rule.id: {k for k, v in evaluate_rule(c, recs).items() if v} for c in rules}
    unreachable = shadowed = 0
    for c in rules:
        if UNREACHABLE_CONDITION in codes(lint_rule(c)):
            unreachable += 1
            assert not fires[c.rule.id], c.rule.when
    for _ in range(400):
        a, b = rng.sample(rules, 2)
        if SHADOWED in codes(lint_against(a, [b])):
            shadowed += 1
            assert fires[a.rule.id] <= fires[b.rule.id], (a.rule.when, b.rule.when)
    assert unreachable > 3 and shadowed > 3, (unreachable, shadowed)  # the check really exercised the claims


# ---- found by the DSL-semantics review at the P2 gate ----------------------------------------------------------------
def test_no_overlap_claim_in_a_gap_no_value_can_fill():
    x = comp("account.age_days > 5", rid="AML-CTR-002")
    y = comp("account.age_days < 6")  # age_days is a whole number: nothing is both > 5 and < 6
    assert OVERLAP not in codes(lint_against(y, [x])) and OVERLAP not in codes(lint_against(x, [y]))
    z = comp("account.age_days < 7")  # 6 fits
    assert OVERLAP in codes(lint_against(z, [x]))
    a = comp("txn.amount > 5", rid="AML-CTR-003")
    b = comp("txn.amount < 5.01")  # amounts have two decimals: 5.01 is excluded, nothing fits
    assert OVERLAP not in codes(lint_against(b, [a]))
    c = comp("txn.amount < 5.02")  # 5.01 fits
    assert OVERLAP in codes(lint_against(c, [a]))


def test_a_live_rule_is_never_inside_a_dead_one():
    live = comp("txn.amount >= 50")
    dead = comp("txn.amount >= 50 && 1 == 2", rid="AML-CTR-002")
    assert SHADOWED not in codes(lint_against(live, [dead]))
    from services.rules.lint import region_of, region_subset
    assert region_subset(region_of(live), region_of(dead)) is False
    assert region_subset(region_of(dead), region_of(live)) is True  # nothing is inside everything


def test_duplicate_detection_ignores_formatting_of_the_aggregate():
    def agg(value, group_by):
        return {"fn": "count", "over": "24h", "window": "sliding", "group_by": group_by, "op": ">=", "value": value}
    a = comp("txn.amount > 5", agg=agg(3, ["customer_id", "txn.channel"]))
    b = comp("txn.amount > 5", rid="AML-CTR-002", agg=agg("3.00", ["txn.channel", "customer_id"]))
    assert DUPLICATE_RULE in codes(lint_against(a, [b]))


# ---- review (dsl-semantics, third re-check): no claim in a gap no contract-valid value can fill -------------------
def _grid_records():
    from itertools import product

    from tests.helpers import rec
    return [rec(i, "2027-03-01T10:00:00", amount=None if x is None else f"{x / 100:.2f}", account__age_days=g)
            for i, (x, g) in enumerate(product([None, *range(400, 800)], [None, *range(12)]))]


@pytest.mark.parametrize("a_when,b_when", [
    ("txn.amount == 5.001", "txn.amount > 5"),
    ("account.age_days in [5.5]", "account.age_days > 5"),
    ("account.age_days between 5 and 6 && account.age_days != 5 && account.age_days != 6", "account.age_days >= 0"),
])
def test_no_overlap_when_one_side_holds_no_representable_value(a_when, b_when):
    from services.rules.diff import find_conflicts
    from tests.helpers import fires
    a = make_rule(id="A-1", when=a_when, aggregate=None, scope={}, action=act("CTR", "high"))
    b = make_rule(id="B-1", when=b_when, aggregate=None, scope={}, action=act("CTR", "low"))
    recs = _grid_records()
    fa, fb = fires(a, recs), fires(b, recs)
    assert not any(fa[k] and fb[k] for k in fa)  # both evaluators: they never fire together
    assert OVERLAP not in codes(lint_against(validate_rule(a), [validate_rule(b)]))
    assert not any(str(c).startswith("SEVERITY_MISMATCH") or "SEVERITY_MISMATCH" in repr(c)
                   for c in find_conflicts(validate_rule(a), [validate_rule(b)]))
