"""Semantic checks: typing, field allow-list, function allow-list, size limits."""
from __future__ import annotations

from . import ast as A
from .fields import (
    FIELDS,
    MAX_ARITH_OPS,
    MAX_EXPR_DEPTH,
    MAX_EXPR_NODES,
    MAX_LITERAL_DIGITS,
    MAX_LITERAL_SCALE,
    MAX_MULTIPLIER,
    T,
)

# function name -> (argument types, result type)
FUNCTIONS: dict[str, tuple[tuple[T, ...], T]] = {
    "abs": ((T.NUM,), T.NUM),
    "lower": ((T.STR,), T.STR),  # ASCII-only in v1
    "upper": ((T.STR,), T.STR),  # ASCII-only in v1
    "len": ((T.STR,), T.NUM),
    # is_null is special-cased: its argument must be a bare field reference
}


def infer(node) -> T:
    if isinstance(node, A.Lit):
        return node.type
    if isinstance(node, A.Field):
        f = FIELDS.get(node.name)
        if f is None:
            raise A.SemanticError(f"unknown field {node.name!r}")
        if not f.expr_usable:
            raise A.SemanticError(f"field {node.name!r} cannot be used in expressions")
        return f.type
    if isinstance(node, A.Neg):
        _expect(node.x, T.NUM, "unary '-'")
        return T.NUM
    if isinstance(node, A.Arith):
        _expect(node.left, T.NUM, f"operator {node.op!r}")
        _expect(node.right, T.NUM, f"operator {node.op!r}")
        return T.NUM
    if isinstance(node, A.Cmp):
        lt, rt = infer(node.left), infer(node.right)
        if lt != rt:
            raise A.SemanticError(f"cannot compare {lt.value} with {rt.value}")
        if node.op in ("<", "<=", ">", ">=") and lt is not T.NUM:
            raise A.SemanticError(f"operator {node.op!r} is only defined for numbers")
        return T.BOOL
    if isinstance(node, A.In):
        xt = infer(node.x)
        if xt not in (T.STR, T.NUM):
            raise A.SemanticError("'in' requires a string or number on the left")
        for item in node.items:
            if item.type != xt:
                raise A.SemanticError("'in' list items must match the left-hand type")
        return T.BOOL
    if isinstance(node, A.Between):
        for part in (node.x, node.lo, node.hi):
            _expect(part, T.NUM, "'between'")
        return T.BOOL
    if isinstance(node, A.Not):
        _expect(node.x, T.BOOL, "'!'")
        return T.BOOL
    if isinstance(node, (A.And, A.Or)):
        for item in node.items:
            _expect(item, T.BOOL, "'&&' / '||'")
        return T.BOOL
    if isinstance(node, A.Call):
        if node.name == "is_null":
            if len(node.args) != 1 or not isinstance(node.args[0], A.Field):
                raise A.SemanticError("is_null() takes exactly one field reference")
            infer(node.args[0])
            return T.BOOL
        sig = FUNCTIONS.get(node.name)
        if sig is None:
            raise A.SemanticError(f"function {node.name!r} is not allowed")
        arg_types, result = sig
        if len(node.args) != len(arg_types):
            raise A.SemanticError(f"{node.name}() takes {len(arg_types)} argument(s)")
        for arg, want in zip(node.args, arg_types, strict=True):
            _expect(arg, want, f"{node.name}()")
        return result
    raise A.SemanticError(f"unsupported node {node!r}")


def _expect(node, want: T, ctx: str) -> None:
    got = infer(node)
    if got != want:
        raise A.SemanticError(f"{ctx} needs {want.value}, got {got.value}")


def check_expression(node, *, want: T = T.BOOL) -> None:
    """Type-check a parsed expression and enforce size limits."""
    if A.depth(node) > MAX_EXPR_DEPTH:
        raise A.SemanticError(f"expression depth exceeds {MAX_EXPR_DEPTH}")
    if A.node_count(node) > MAX_EXPR_NODES:
        raise A.SemanticError(f"expression has more than {MAX_EXPR_NODES} nodes")
    got = infer(node)
    if got != want:
        raise A.SemanticError(f"expression must be {want.value}, got {got.value}")
    check_numeric_safety(node)


def _walk(node):
    yield node
    for k in A.children(node):
        yield from _walk(k)


def _literal_of(node):
    """Return the Decimal if node is a numeric literal or a negated one, else None."""
    if isinstance(node, A.Lit) and node.type is T.NUM:
        return node.value
    if isinstance(node, A.Neg) and isinstance(node.x, A.Lit) and node.x.type is T.NUM:
        return -node.x.value
    return None


def check_numeric_safety(node) -> None:
    """Bound literals, multiplication and operator count so decimal math stays exact."""
    arith_ops = 0
    for n in _walk(node):
        if isinstance(n, A.Lit) and n.type is T.NUM:
            sign, digits, exp = n.value.as_tuple()
            scale = max(0, -exp)
            sig = len(digits) if exp >= 0 else max(len(digits), scale)
            if sig > MAX_LITERAL_DIGITS or scale > MAX_LITERAL_SCALE:
                raise A.SemanticError(
                    f"numeric literal {A.fmt_decimal(n.value)} exceeds {MAX_LITERAL_DIGITS} digits "
                    f"or {MAX_LITERAL_SCALE} decimal places"
                )
        if isinstance(n, A.Arith):
            arith_ops += 1
            if n.op == "*":
                lits = [v for v in (_literal_of(n.left), _literal_of(n.right)) if v is not None]
                if not lits:
                    raise A.SemanticError("'*' needs a numeric literal operand")
                if min(abs(v) for v in lits) > MAX_MULTIPLIER:
                    raise A.SemanticError(f"'*' literal operand must not exceed {MAX_MULTIPLIER}")
    if arith_ops > MAX_ARITH_OPS:
        raise A.SemanticError(f"more than {MAX_ARITH_OPS} arithmetic operators in one expression")
