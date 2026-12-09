import pytest

from services.rules.dsl import ast as A
from services.rules.dsl.check import check_expression
from services.rules.dsl.parser import parse_expression


def ok(text):
    node = parse_expression(text)
    check_expression(node)
    return A.to_canonical(node)


def bad_parse(text):
    with pytest.raises(A.ParseError):
        parse_expression(text)


def bad_check(text):
    node = parse_expression(text)
    with pytest.raises(A.SemanticError):
        check_expression(node)


def test_canonical_is_whitespace_and_paren_insensitive():
    a = ok("txn.type=='cash_deposit'&&txn.amount>=1000.00")
    b = ok("  ( txn.type == 'cash_deposit' )   &&   ( txn.amount >= 1000 )  ")
    assert a == b == "((txn.type == 'cash_deposit') && (txn.amount >= 1000))"


def test_precedence_and_associativity():
    assert ok("txn.amount + 1 * 2 > 3 || !(txn.type == 'wire') && true") == \
        "(((txn.amount + (1 * 2)) > 3) || ((!(txn.type == 'wire')) && true))"


def test_in_between_and_functions():
    assert ok("txn.channel in ['atm', 'branch']") == "(txn.channel in ['atm', 'branch'])"
    assert ok("txn.amount between 10 and 20") == "(txn.amount between 10 and 20)"
    assert ok("upper(lower(txn.type)) == 'WIRE'") == "(upper(lower(txn.type)) == 'WIRE')"
    assert ok("is_null(txn.channel)") == "is_null(txn.channel)"
    assert ok("len(txn.type) > 3") == "(len(txn.type) > 3)"


@pytest.mark.parametrize("text", [
    "", "   ", "txn.type ==", "== 'x'", "txn.amount > 1 > 2", "a b", "txn.type = 'x'",
    "txn.amount / 2 > 1",  # division is not in v1
    "txn.type == \"x\"",  # double quotes
    "txn.type == 'it''s'",  # no escapes
    "txn.type =~ 'x'",  # no regex
    "txn.amount > 1; drop table x",
    "txn.amount in []", "txn.amount in [txn.amount]", "(((", "in == 1", "txn.amount between 1 2",
    "a.b(1)",  # dotted function name
])
def test_rejects_malformed(text):
    with pytest.raises((A.ParseError, A.SemanticError)):
        check_expression(parse_expression(text))


@pytest.mark.parametrize("text", [
    "nope.field == 'x'",  # unknown field
    "txn.ts > 1",  # timestamp not usable in expressions
    "txn.amount == 'x'",  # type mismatch
    "txn.type < 'z'",  # string ordering not defined
    "txn.amount",  # not boolean
    "!txn.amount",  # not on a number
    "lower(txn.amount) == 'x'",  # wrong argument type
    "exec('x') == 1",  # function not allowed
    "regex(txn.type) == 'x'",
    "is_null(txn.amount + 1)",  # needs a bare field
    "abs(txn.amount, 2) > 1",  # arity
    "txn.channel in [1, 2]",  # list type mismatch
])
def test_semantic_errors(text):
    bad_check(text)


def test_depth_and_node_limits():
    deep = "!(" * 25 + "true" + ")" * 25  # 25 nested negations: depth 26 > 20
    bad_check(deep)
    wide = " || ".join(["txn.amount > 1"] * 80)  # > 200 nodes
    bad_check(wide)
    bad_parse("(" * 100 + "true" + ")" * 100)  # nesting guard, no RecursionError
    bad_parse("a" * 3000)  # length guard


@pytest.mark.parametrize("text", [
    "txn.amount * txn.amount > 1",  # needs a literal operand
    "txn.amount * 101 > 1",  # multiplier too large
    "txn.amount > 1234567890123",  # 13 digits
    "txn.amount > 0.00001",  # scale 5
    "txn.amount + 1 + 1 + 1 + 1 + 1 + 1 + 1 > 0",  # 7 operators
    "txn.amount * 2 * 2 > 0 && txn.amount * 3 * 3 > 0",  # 4 operators ok? (see below)
])
def test_numeric_safety_limits(text):
    node = parse_expression(text)
    if text.startswith("txn.amount * 2 * 2"):
        check_expression(node)  # 4 operators, literal operands present: allowed
        return
    with pytest.raises(A.SemanticError):
        check_expression(node)


def test_negative_literal_multiplier():
    assert ok("txn.amount * -1 < 0") == "((txn.amount * (-1)) < 0)"
