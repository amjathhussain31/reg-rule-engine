"""Pinned semantics, checked against BOTH evaluators (tests.helpers.fires asserts agreement)."""
from tests.helpers import fires, make_rule, rec

JAN2 = "2027-01-02T00:00:00"
JAN3 = "2027-01-03T00:00:00"


def sum_rule(**agg):
    r = make_rule()
    r["aggregate"].update(agg)
    return r


def test_window_is_closed_at_the_lower_bound():
    records = [
        rec(1, JAN2, "600000.00"),
        rec(2, JAN3, "400000.00"),  # exactly 24h after rec 1: rec 1 is inside the window
        rec(3, "2027-01-03T00:00:01", "400000.00"),  # 24h + 1s after rec 1: rec 1 falls out
    ]
    out = fires(sum_rule(), records)
    assert out == {"t001": False, "t002": True, "t003": False}


def test_rows_with_equal_timestamps_see_each_other():
    out = fires(sum_rule(), [rec(1, JAN2, "600000.00"), rec(2, JAN2, "600000.00")])
    assert out == {"t001": True, "t002": True}


def test_groups_are_independent_and_nulls_group_together():
    r = sum_rule(group_by=["txn.country"], value="500.00")
    records = [rec(1, JAN2, "300.00", txn__country=None), rec(2, JAN2, "300.00", cust="C2", txn__country=None),
               rec(3, JAN2, "300.00", txn__country="IN")]
    out = fires(r, records)
    assert out == {"t001": True, "t002": True, "t003": False}  # the two NULL-country rows form one group


def test_null_comparison_is_false_and_negation_of_it_is_true():
    r = make_rule(when="!(txn.channel == 'atm')", aggregate=None)
    r["scope"] = {}
    out = fires(r, [rec(1, JAN2, txn__channel=None), rec(2, JAN2, txn__channel="atm"),
                    rec(3, JAN2, txn__channel="branch")])
    assert out == {"t001": True, "t002": False, "t003": True}


def test_null_in_arithmetic_propagates_to_a_false_comparison():
    r = make_rule(when="txn.amount * 2 > 100", aggregate=None)
    r["scope"] = {}
    out = fires(r, [rec(1, JAN2, None), rec(2, JAN2, "50.01"), rec(3, JAN2, "50.00")])
    assert out == {"t001": False, "t002": True, "t003": False}


def test_sum_over_only_null_values_is_null_hence_false():
    r = sum_rule(op="<=", value="999999999")
    out = fires(r, [rec(1, JAN2, None)])
    assert out == {"t001": False}  # NULL <= x is false, not true


def test_count_ignores_nulls_only_when_a_field_is_given():
    base = make_rule()
    base["aggregate"] = {"fn": "count", "over": "1h", "window": "sliding", "group_by": ["customer_id"],
                         "op": ">=", "value": 2}
    records = [rec(1, JAN2, None), rec(2, "2027-01-02T00:30:00", None)]
    assert fires(base, records) == {"t001": False, "t002": True}  # counts rows
    with_field = make_rule()
    with_field["aggregate"] = {**base["aggregate"], "field": "txn.amount"}
    assert fires(with_field, records) == {"t001": False, "t002": False}  # NULL amounts not counted


def test_count_distinct_and_min_max():
    cd = make_rule()
    cd["aggregate"] = {"fn": "count_distinct", "field": "txn.channel", "over": "1d", "window": "sliding",
                       "group_by": ["customer_id"], "op": ">=", "value": 2}
    cd["scope"] = {}
    records = [rec(1, JAN2, "1.00", txn__channel="atm"), rec(2, "2027-01-02T01:00:00", "1.00", txn__channel="atm"),
               rec(3, "2027-01-02T02:00:00", "1.00", txn__channel=None),
               rec(4, "2027-01-02T03:00:00", "1.00", txn__channel="branch")]
    assert fires(cd, records) == {"t001": False, "t002": False, "t003": False, "t004": True}
    mx = make_rule()
    mx["aggregate"] = {"fn": "max", "field": "txn.amount", "over": "1d", "window": "sliding",
                       "group_by": ["customer_id"], "op": ">", "value": "99.99"}
    mx["scope"] = {}
    out = fires(mx, [rec(1, JAN2, "100.00"), rec(2, "2027-01-02T01:00:00", "1.00")])
    assert out == {"t001": True, "t002": True}  # the 100.00 row is still inside t002's window


def test_effective_period_is_half_open_utc_and_applies_to_the_triggering_row():
    r = make_rule(aggregate=None)
    r["scope"] = {}
    r["effective"] = {"from": "2027-01-01", "to": "2027-01-03"}
    records = [rec(1, "2026-12-31T23:59:59"), rec(2, "2027-01-01T00:00:00"),
               rec(3, "2027-01-02T23:59:59"), rec(4, "2027-01-03T00:00:00")]
    assert fires(r, records) == {"t001": False, "t002": True, "t003": True, "t004": False}


def test_history_before_effective_date_counts_toward_the_window():
    r = sum_rule(over="2d")
    records = [rec(1, "2026-12-31T20:00:00", "600000.00"), rec(2, "2027-01-01T01:00:00", "400000.00")]
    assert fires(r, records) == {"t001": False, "t002": True}


def test_scope_filters_rows_out_of_both_the_trigger_and_the_window():
    r = sum_rule()
    records = [rec(1, JAN2, "900000.00", customer__segment="corp"),  # out of scope: not counted
               rec(2, "2027-01-02T01:00:00", "200000.00")]
    assert fires(r, records) == {"t001": False, "t002": False}


def test_when_filters_rows_out_of_the_window():
    r = sum_rule()
    records = [rec(1, JAN2, "900000.00", txn__type="wire"),
               rec(2, "2027-01-02T01:00:00", "200000.00")]
    assert fires(r, records) == {"t001": False, "t002": False}


def test_functions_and_between_and_in():
    r = make_rule(when="upper(txn.type) == 'CASH_DEPOSIT' && txn.amount between 10 and 20 "
                       "&& txn.country in ['IN', 'AE'] && len(customer.segment) > 3 && !is_null(customer.risk)",
                  aggregate=None)
    r["scope"] = {}
    records = [rec(1, JAN2, "10.00"), rec(2, JAN2, "20.00"), rec(3, JAN2, "20.01"),
               rec(4, JAN2, "15.00", txn__country="US"), rec(5, JAN2, "15.00", customer__risk=None),
               rec(6, JAN2, "15.00", customer__segment="sme")]
    out = fires(r, records)
    assert out == {"t001": True, "t002": True, "t003": False, "t004": False, "t005": False, "t006": False}
