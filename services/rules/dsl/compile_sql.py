"""Compile a validated rule to DuckDB SQL.

Semantics contract (shared with the Python reference evaluator):

* Two-valued logic. Every comparison, `in` and `between` is wrapped in
  COALESCE(..., FALSE), so a NULL operand makes the test false and `!` of that
  test is true. This differs from raw SQL three-valued logic on purpose.
* Arithmetic propagates NULL; comparisons absorb it.
* Aggregates run over a closed interval [t.ts - over, t.ts] per group, counting
  only rows that match scope AND `when`. Rows with an identical timestamp are
  all inside each other's window (RANGE frame semantics).
* A rule fires on row t when t matches, t is inside the effective period (UTC,
  [from, to)), and the aggregate comparison is true (NULL aggregate = false).
"""
from __future__ import annotations

from . import ast as A
from .fields import FIELDS, TABLE
from .schema import CompiledRule

_SQL_CMP = {"==": "=", "!=": "<>", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def expr_sql(node) -> str:
    if isinstance(node, A.Lit):
        if isinstance(node.value, bool):
            return "TRUE" if node.value else "FALSE"
        if isinstance(node.value, str):
            return _q(node.value)
        return A.fmt_decimal(node.value)
    if isinstance(node, A.Field):
        return FIELDS[node.name].column
    if isinstance(node, A.Neg):
        return f"(-{expr_sql(node.x)})"
    if isinstance(node, A.Arith):
        return f"({expr_sql(node.left)} {node.op} {expr_sql(node.right)})"
    if isinstance(node, A.Cmp):
        return f"COALESCE(({expr_sql(node.left)} {_SQL_CMP[node.op]} {expr_sql(node.right)}), FALSE)"
    if isinstance(node, A.In):
        items = ", ".join(expr_sql(i) for i in node.items)
        return f"COALESCE(({expr_sql(node.x)} IN ({items})), FALSE)"
    if isinstance(node, A.Between):
        return f"COALESCE(({expr_sql(node.x)} BETWEEN {expr_sql(node.lo)} AND {expr_sql(node.hi)}), FALSE)"
    if isinstance(node, A.Not):
        return f"(NOT {expr_sql(node.x)})"
    if isinstance(node, A.And):
        return "(" + " AND ".join(expr_sql(i) for i in node.items) + ")"
    if isinstance(node, A.Or):
        return "(" + " OR ".join(expr_sql(i) for i in node.items) + ")"
    if isinstance(node, A.Call):
        if node.name == "is_null":
            return f"({expr_sql(node.args[0])} IS NULL)"
        fn = {"abs": "ABS", "lower": "LOWER", "upper": "UPPER", "len": "LENGTH"}[node.name]
        return f"{fn}({expr_sql(node.args[0])})"
    raise TypeError(f"unknown node {node!r}")


def match_sql(c: CompiledRule) -> str:
    """Predicate: scope AND when."""
    rule = c.rule
    parts = []
    if rule.scope.segments:
        parts.append(f"COALESCE(customer_segment IN ({', '.join(_q(s) for s in rule.scope.segments)}), FALSE)")
    if rule.scope.channels:
        parts.append(f"COALESCE(txn_channel IN ({', '.join(_q(s) for s in rule.scope.channels)}), FALSE)")
    if rule.scope.currency:
        parts.append(f"COALESCE(txn_currency = {_q(rule.scope.currency)}, FALSE)")
    parts.append(expr_sql(c.when_ast))
    return "(" + " AND ".join(parts) + ")"


def effective_sql(c: CompiledRule) -> str:
    eff = c.rule.effective
    parts = [f"ts >= TIMESTAMP '{eff.from_.isoformat()} 00:00:00'"]
    if eff.to is not None:
        parts.append(f"ts < TIMESTAMP '{eff.to.isoformat()} 00:00:00'")
    return "(" + " AND ".join(parts) + ")"


def _window_agg(c: CompiledRule) -> str:
    agg = c.rule.aggregate
    col = FIELDS[agg.field].column if agg.field else None
    if agg.fn == "count" and col is None:
        return "COUNT(CASE WHEN _match THEN 1 END)"
    if agg.fn == "count":
        return f"COUNT(CASE WHEN _match THEN {col} END)"
    if agg.fn == "count_distinct":
        return f"COUNT(DISTINCT CASE WHEN _match THEN {col} END)"
    return f"{agg.fn.upper()}(CASE WHEN _match THEN {col} END)"


def compile_to_sql(c: CompiledRule, table: str = TABLE) -> str:
    """Return SQL yielding (txn_id, fires) for every row in `table`."""
    base = (
        f"SELECT *, {match_sql(c)} AS _match, {effective_sql(c)} AS _eff FROM {table}"
    )
    agg = c.rule.aggregate
    if agg is None:
        return (
            f"WITH base AS ({base}) "
            "SELECT txn_id, (_match AND _eff) AS fires FROM base ORDER BY txn_id"
        )
    part = ", ".join(FIELDS[g].column for g in agg.group_by)
    seconds = int(c.window.total_seconds())
    op = _SQL_CMP[agg.op]
    value = A.fmt_decimal(c.agg_value)
    return (
        f"WITH base AS ({base}), "
        f"agg AS (SELECT txn_id, _match, _eff, {_window_agg(c)} OVER ("
        f"PARTITION BY {part} ORDER BY ts "
        f"RANGE BETWEEN INTERVAL '{seconds} seconds' PRECEDING AND CURRENT ROW) AS _agg FROM base) "
        f"SELECT txn_id, (_match AND _eff AND COALESCE((_agg {op} {value}), FALSE)) AS fires "
        "FROM agg ORDER BY txn_id"
    )
