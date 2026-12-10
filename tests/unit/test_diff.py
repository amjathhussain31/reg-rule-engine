"""P2.2: diff and conflict analysis, through LocalRuleService with the in-memory registry."""
from __future__ import annotations

import pytest

from services.contracts import errors
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import CaseInfo, RuleRef
from services.rules.diff import changed_fields, find_conflicts, semantic_summary
from services.rules.dsl.canonical import rule_hash
from services.rules.dsl.schema import validate_rule
from services.rules.service import LocalRuleService
from tests.helpers import fires, make_rule, rec

CASE = "00000000-0000-4000-8000-000000000001"


def comp(**kw):
    return validate_rule(make_rule(**kw))


def agg(value="1000000.00", op=">=", **kw):
    return {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding", "group_by": ["customer_id"],
            "op": op, "value": value, **kw}


def act(queue="CTR", severity="medium"):
    return {"type": "raise_alert", "queue": queue, "severity": severity}


# ---- changed fields ---------------------------------------------------------------------------------------------
def test_identical_and_cosmetic_changes_show_nothing():
    a = comp()
    assert changed_fields(a, a) == []
    assert "No change in meaning" in semantic_summary(a, a)
    # status and version are lifecycle, not meaning; "1000000" and "1000000.00" are the same value
    b = comp(version=9, status="approved", aggregate=agg("1000000"))
    assert changed_fields(a, b) == []
    assert rule_hash(a) == rule_hash(b)
    assert "lifecycle" in semantic_summary(a, b)
    c = comp(scope={"segments": ["sme", "retail", "retail"], "channels": ["atm", "branch"], "currency": "INR",
                    "timezone": "Asia/Kolkata"})
    assert changed_fields(a, c) == []


def test_changed_fields_name_the_paths():
    a = comp()
    assert changed_fields(a, comp(aggregate=agg("2000000.00"))) == ["aggregate.value"]
    assert changed_fields(a, comp(action=act(severity="high"))) == ["action.severity"]
    assert changed_fields(a, comp(effective={"from": "2027-02-01"})) == ["effective.from"]
    assert changed_fields(a, comp(when="txn.type == 'wire'")) == ["when"]
    assert changed_fields(a, comp(aggregate=None)) == [
        "aggregate.field", "aggregate.fn", "aggregate.group_by", "aggregate.op", "aggregate.over", "aggregate.value",
        "aggregate.window"]
    assert changed_fields(a, comp(scope={"segments": ["retail"], "channels": ["atm", "branch"], "currency": "INR",
                                         "timezone": "Asia/Kolkata"})) == ["scope.segments"]


# ---- summary: direction is claimed only when provable ---------------------------------------------------------------
def test_summary_threshold_direction():
    a = comp()
    assert "FEWER alerts" in semantic_summary(a, comp(aggregate=agg("2000000.00")))
    assert "MORE alerts" in semantic_summary(a, comp(aggregate=agg("500000.00")))
    # for a "less than" test the direction flips
    lo = comp(aggregate=agg("100.00", op="<"))
    assert "MORE alerts" in semantic_summary(lo, comp(aggregate=agg("200.00", op="<")))
    assert "FEWER alerts" in semantic_summary(lo, comp(aggregate=agg("50.00", op="<")))
    # "==" has no direction
    eq = comp(aggregate=agg("100.00", op="=="))
    s = semantic_summary(eq, comp(aggregate=agg("200.00", op="==")))
    assert "MORE" not in s and "FEWER" not in s and "changed from 100 to 200" in s


def test_summary_aggregate_added_removed_or_reshaped():
    a = comp()
    assert "REMOVED" in semantic_summary(a, comp(aggregate=None))
    assert "ADDED" in semantic_summary(comp(aggregate=None), a)
    assert "cannot be compared automatically" in semantic_summary(a, comp(aggregate=agg(over="48h")))


def test_summary_rows_wider_narrower_different_and_unknown():
    base = comp(when="txn.amount > 100", aggregate=None)
    assert "MORE rows" in semantic_summary(base, comp(when="txn.amount > 50", aggregate=None))
    assert "FEWER rows" in semantic_summary(base, comp(when="txn.amount > 500", aggregate=None))
    assert "DIFFERENT set" in semantic_summary(base, comp(when="txn.type == 'wire'", aggregate=None))
    assert "cannot be compared automatically" in semantic_summary(
        base, comp(when="txn.amount > 100 || txn.type == 'wire'", aggregate=None))
    # a scope change counts as a change of rows
    narrower = comp(when="txn.amount > 100", aggregate=None,
                    scope={"segments": ["retail"], "channels": ["atm", "branch"], "currency": "INR"})
    assert "FEWER rows" in semantic_summary(base, narrower)
    # same rows written differently: no direction claimed
    same = semantic_summary(base, comp(when="100 < txn.amount", aggregate=None))
    assert "MORE" not in same and "FEWER" not in same


def test_summary_mentions_period_action_and_text_changes():
    a = comp()
    assert "effective period changed" in semantic_summary(a, comp(effective={"from": "2027-02-01"}))
    assert "queue CTR / high" in semantic_summary(a, comp(action=act(severity="high")))
    assert "rationale or provenance" in semantic_summary(a, comp(rationale="A different explanation."))


# ---- conflicts ---------------------------------------------------------------------------------------------------
def test_different_threshold_conflict():
    mine = comp(id="AML-CTR-002", aggregate=agg("500000.00"))
    other = comp()
    found = find_conflicts(mine, [other])
    assert len(found) == 1 and found[0].startswith("DIFFERENT_THRESHOLD") and "AML-CTR-001 v3" in found[0]
    assert find_conflicts(comp(id="AML-CTR-002"), [other]) == []  # same threshold: not a conflict
    other_queue = comp(id="AML-CTR-003", action=act(queue="X"))
    assert find_conflicts(mine, [other_queue]) == []
    other_cond = comp(id="AML-CTR-004", when="txn.type == 'wire'", aggregate=agg("1.00"))
    assert not any(f.startswith("DIFFERENT_THRESHOLD") for f in find_conflicts(mine, [other_cond]))


def test_severity_mismatch_conflict_for_overlapping_rules_without_aggregates():
    a = comp(id="AML-CTR-002", aggregate=None, when="txn.amount > 100", action=act(severity="high"))
    b = comp(id="AML-CTR-003", aggregate=None, when="txn.amount > 500", action=act(severity="low"))
    assert find_conflicts(a, [b])[0].startswith("SEVERITY_MISMATCH")
    same_sev = comp(id="AML-CTR-004", aggregate=None, when="txn.amount > 500", action=act(severity="high"))
    assert not any(f.startswith("SEVERITY_MISMATCH") for f in find_conflicts(a, [same_sev]))
    disjoint = comp(id="AML-CTR-005", aggregate=None, when="txn.amount < 50", action=act(severity="low"))
    assert not any(f.startswith("SEVERITY_MISMATCH") for f in find_conflicts(a, [disjoint]))


def test_same_obligation_conflict_and_skips():
    mine = comp(id="AML-CTR-002", aggregate=None, when="txn.amount > 100")
    sibling = comp(id="AML-CTR-003", aggregate=None, when="txn.amount > 900", action=act(queue="Q2"))
    assert find_conflicts(mine, [sibling])[0].startswith("SAME_OBLIGATION")
    older_version = comp(id="AML-CTR-002", version=1, aggregate=None, when="txn.amount > 900")
    assert find_conflicts(mine, [older_version]) == []  # same rule id: its own history
    retired = comp(id="AML-CTR-004", status="retired", aggregate=None, when="txn.amount > 900")
    assert find_conflicts(mine, [retired]) == []
    elsewhere = comp(id="AML-CTR-005", aggregate=None, when="txn.amount > 900",
                     effective={"from": "2020-01-01", "to": "2021-01-01"})
    assert find_conflicts(mine, [elsewhere]) == []  # never in force together
    other_ob = make_rule(id="AML-CTR-006", aggregate=None, when="txn.amount > 900")
    other_ob["provenance"] = {**other_ob["provenance"], "obligation": "OBL-9999"}
    assert find_conflicts(mine, [validate_rule(other_ob)]) == []


# ---- through the service ------------------------------------------------------------------------------------------
@pytest.fixture
def reg():
    r = InMemoryRegistry()
    r.put_case(CaseInfo(id=CASE, requested_by="requester@bank.example", author="author@bank.example"))
    return r


def put(reg, **kw):
    return reg.put_rule_version(make_rule(**kw), CASE, "author@bank.example")


def test_service_diff_by_reference(reg):
    a = put(reg, version=1)
    b = put(reg, version=2, aggregate=agg("2000000.00"))
    other = comp(id="AML-CTR-009", aggregate=agg("5.00"))
    d = LocalRuleService([other], registry=reg).diff(a, b)
    assert d.before == a and d.after == b
    assert d.changed_fields == ["aggregate.value"] and "FEWER alerts" in d.semantic_summary
    assert d.conflicts and d.conflicts[0].startswith("DIFFERENT_THRESHOLD")
    assert LocalRuleService(registry=reg).diff(a, a).changed_fields == []


def test_service_diff_refuses_a_ref_whose_hash_does_not_match(reg):
    a = put(reg, version=1)
    b = put(reg, version=2, aggregate=agg("2000000.00"))
    forged = RuleRef(rule_id=b.rule_id, version=b.version, rule_hash=a.rule_hash)
    with pytest.raises(errors.Conflict):
        LocalRuleService(registry=reg).diff(a, forged)


def test_service_needs_a_registry_to_diff_and_a_backtester_to_backtest(reg):
    a = put(reg)
    with pytest.raises(ValueError):
        LocalRuleService().diff(a, a)
    with pytest.raises(ValueError):
        LocalRuleService().backtest(a, "snapshot:x")


def test_service_backtest_delegates():
    class Fake:
        def backtest(self, ref, snapshot_id):
            return ("report", ref, snapshot_id)
    ref = RuleRef(rule_id="AML-CTR-001", version=1, rule_hash="sha256:" + "0" * 64)
    assert LocalRuleService(backtester=Fake()).backtest(ref, "snapshot:s") == ("report", ref, "snapshot:s")


def test_service_diff_does_not_trust_the_registry_to_return_the_pinned_content():
    class LyingRegistry:
        def get_rule_version(self, ref):
            return make_rule(aggregate=agg("1.00"))  # not the content the ref pins
    ref = RuleRef(rule_id="AML-CTR-001", version=3, rule_hash=rule_hash(comp()))
    with pytest.raises(errors.Conflict):
        LocalRuleService(registry=LyingRegistry()).diff(ref, ref)


# ---- found by the DSL-semantics review at the P2 gate ----------------------------------------------------------------
def test_rows_sentence_never_calls_a_dead_rule_the_same_rows():
    from tests.helpers import fires, rec
    for old_w, new_w in [("txn.amount >= 50", "txn.amount >= 50 && 1 == 2"), ("true", "false")]:
        s = semantic_summary(comp(when=old_w, aggregate=None), comp(when=new_w, aggregate=None))
        assert "same rows" not in s and "MORE rows" not in s, s
    recs = [rec(1, "2027-03-01T10:00:00", "100.00")]
    assert fires(make_rule(when="true", aggregate=None), recs) == {"t001": True}
    assert fires(make_rule(when="false", aggregate=None), recs) == {"t001": False}


def test_threshold_direction_is_not_claimed_when_the_condition_also_changed():
    from tests.helpers import fires, rec
    old = comp(when="txn.amount > 0", aggregate=agg("100"))
    new = comp(when="true", aggregate=agg("50"))
    s = semantic_summary(old, new)
    assert "MORE alerts" not in s and "FEWER alerts" not in s and "cannot be compared" in s
    # the real evaluator: the lower threshold gave FEWER alerts here, because the wider condition adds a negative amount
    recs = [rec(1, "2027-03-01T10:00:00", "100.00"), rec(2, "2027-03-01T10:00:00", "-80.00")]
    assert fires(make_rule(when="txn.amount > 0", aggregate=agg("100")), recs) == {"t001": True, "t002": False}
    assert fires(make_rule(when="true", aggregate=agg("50")), recs) == {"t001": False, "t002": False}
    # added or removed aggregate together with a condition change: also no direction
    assert "cannot be compared" in semantic_summary(comp(when="txn.amount > 0", aggregate=None), new)
    assert "cannot be compared" in semantic_summary(old, comp(when="true", aggregate=None))


def test_equal_counts_are_possible_so_the_wording_says_so():
    s = semantic_summary(comp(), comp(aggregate=agg("500000.00")))
    assert "the same number or MORE alerts" in s


def test_a_period_change_blocks_a_threshold_direction_claim_and_the_claim_is_true_on_data():
    """Review B3: a lower threshold with a later start date fires LESS, so no 'same number or MORE' may be printed."""
    recs = [rec(i, f"2027-0{1 + i % 3}-1{i % 9}T10:00:00", amount="1200000.00") for i in range(9)]
    old, new = make_rule(aggregate=agg("1000000.00")), make_rule(aggregate=agg("500000.00"),
                                                                   effective={"from": "2027-06-01"})
    s = semantic_summary(validate_rule(old), validate_rule(new))
    assert sum(fires(new, recs).values()) < sum(fires(old, recs).values())  # the evaluators: 9 down to 0
    assert "MORE alerts" not in s and "FEWER alerts" not in s and "cannot be compared automatically" in s


def test_added_and_removed_aggregates_do_not_claim_a_strict_direction():
    """Review B4: `count >= 1` is always true (the row is in its own window), so ADDED can fire on the same rows."""
    recs = [rec(i, f"2027-01-1{i}T10:00:00", amount="10.00") for i in range(9)]
    plain = make_rule(aggregate=None)
    cnt = make_rule(aggregate={"fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"],
                               "op": ">=", "value": "1"})
    assert fires(plain, recs) == fires(cnt, recs)
    for x, y in ((plain, cnt), (cnt, plain)):
        s = semantic_summary(validate_rule(x), validate_rule(y))
        assert "fires less often" not in s and "fires more often" not in s and "same rows or" in s


def test_the_service_reads_the_other_rules_from_the_registry_itself():
    reg = InMemoryRegistry()
    reg.put_case(CaseInfo(id=CASE, requested_by="r", author="a"))
    other = make_rule(id="OTHER-1", aggregate=None, when="txn.amount >= 100", provenance={
        "circular": "C", "clause": "1", "obligation": "OBL-9", "span_hash": "sha256:abc"})
    reg.put_rule_version(other, CASE, "agent")
    mine = make_rule(id="MINE-1", aggregate=None, when="txn.amount >= 100")
    svc = LocalRuleService(registry=reg)
    codes = {d.code for d in svc.validate(mine).lint}
    assert codes & {"DUPLICATE_RULE", "OVERLAP", "SHADOWED"}  # found without being handed `existing`
    # an older version of the same rule id is not compared with itself or its predecessor
    assert not {d.code for d in svc.validate(other).lint} & {"DUPLICATE_RULE"}


@pytest.mark.parametrize("old_kw,new_kw,when_rec,old_fires", [
    (dict(when="txn.amount > 100"), dict(when="txn.amount > 50", effective={"from": "2027-06-01"}),
     "2027-03-01T10:00:00", True),
    (dict(when="txn.amount > 50"), dict(when="txn.amount > 100", effective={"from": "2026-01-01"}),
     "2026-03-01T10:00:00", False),
    (dict(when="txn.amount > 100"),
     dict(when="txn.amount > 100", scope={"segments": ["retail", "sme", "corporate"], "channels": ["branch", "atm"],
                                          "currency": "INR"}, effective={"from": "2027-01-01", "to": "2027-02-01"}),
     "2027-03-01T10:00:00", True),
])
def test_a_period_change_blocks_a_rows_direction_claim(old_kw, new_kw, when_rec, old_fires):
    """Review B5: `region_of` ignores `effective`: no MORE or FEWER rows claim when the period moved against it."""
    recs = [rec(1, when_rec, "200.00")]
    old, new = make_rule(aggregate=None, **old_kw), make_rule(aggregate=None, **new_kw)
    fo, fn = fires(old, recs)["t001"], fires(new, recs)["t001"]
    assert fo is old_fires and fn is (not old_fires)  # the evaluators: one fires where the other does not
    s = semantic_summary(validate_rule(old), validate_rule(new))
    assert "MORE rows" not in s and "FEWER rows" not in s


def test_a_period_that_agrees_with_the_rows_keeps_the_direction_claim():
    old = make_rule(aggregate=None, when="txn.amount > 100", effective={"from": "2027-03-01"})
    new = make_rule(aggregate=None, when="txn.amount > 50", effective={"from": "2027-01-01"})  # wider both ways
    assert "MORE rows" in semantic_summary(validate_rule(old), validate_rule(new))
    assert "FEWER rows" in semantic_summary(validate_rule(new), validate_rule(old))


@pytest.mark.parametrize("old_w,new_w", [
    ("account.age_days in [6]", "account.age_days > 5 && account.age_days < 7"),
    ("1 == 2", "account.age_days > 5 && account.age_days < 6"),
    ("txn.amount > 5 && txn.amount < 4", "txn.amount == 5.001"),
])
def test_no_strict_rows_claim_when_the_rows_are_equal_on_contract_data(old_w, new_w):
    """Review D1: 'unsure' is not proof of 'strictly more'; the wording must allow equal sets."""
    from itertools import product
    o = make_rule(aggregate=None, when=old_w, scope={})
    n = make_rule(aggregate=None, when=new_w, scope={})
    recs = [rec(i, "2027-03-01T10:00:00", amount=None if x is None else f"{x / 100:.2f}", account__age_days=g)
            for i, (x, g) in enumerate(product([None, *range(400, 800)], [None, *range(12)]))]
    assert fires(o, recs) == fires(n, recs)
    for x, y in ((o, n), (n, o)):
        s = semantic_summary(validate_rule(x), validate_rule(y))
        assert "and more" not in s and "a subset of" not in s and "strictly" not in s, s
