"""Python reference evaluator.

Deliberately written as the simplest possible implementation (per-row
interpretation, naive window scan) and *independently* of the SQL compiler, so
that disagreements between the two reveal real bugs. Records are dicts keyed by
DSL field name; `txn.ts` is a naive UTC datetime.
"""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal, localcontext

from . import ast as A
from .schema import CompiledRule


def eval_expr(node, rec: dict):
    if isinstance(node, A.Lit):
        return node.value
    if isinstance(node, A.Field):
        return rec.get(node.name)
    if isinstance(node, A.Neg):
        v = eval_expr(node.x, rec)
        return None if v is None else -v
    if isinstance(node, A.Arith):
        a, b = eval_expr(node.left, rec), eval_expr(node.right, rec)
        if a is None or b is None:
            return None
        a, b = Decimal(a), Decimal(b)
        return a + b if node.op == "+" else a - b if node.op == "-" else a * b
    if isinstance(node, A.Cmp):
        a, b = eval_expr(node.left, rec), eval_expr(node.right, rec)
        if a is None or b is None:
            return False
        return {
            "==": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b,
        }[node.op]
    if isinstance(node, A.In):
        x = eval_expr(node.x, rec)
        if x is None:
            return False
        return any(x == i.value for i in node.items)
    if isinstance(node, A.Between):
        x, lo, hi = (eval_expr(p, rec) for p in (node.x, node.lo, node.hi))
        if x is None or lo is None or hi is None:
            return False
        return lo <= x <= hi
    if isinstance(node, A.Not):
        return not eval_expr(node.x, rec)
    if isinstance(node, A.And):
        return all(eval_expr(i, rec) for i in node.items)
    if isinstance(node, A.Or):
        return any(eval_expr(i, rec) for i in node.items)
    if isinstance(node, A.Call):
        if node.name == "is_null":
            return rec.get(node.args[0].name) is None
        v = eval_expr(node.args[0], rec)
        if v is None:
            return None
        if node.name == "abs":
            return abs(v)
        if node.name in ("lower", "upper"):
            assert v.isascii(), "lower/upper are ASCII-only in DSL v1"
            return v.lower() if node.name == "lower" else v.upper()
        if node.name == "len":
            return len(v)
    raise TypeError(f"cannot evaluate {node!r}")


def _scope_ok(c: CompiledRule, rec: dict) -> bool:
    s = c.rule.scope
    if s.segments and rec.get("customer.segment") not in s.segments:
        return False
    if s.channels and rec.get("txn.channel") not in s.channels:
        return False
    if s.currency and rec.get("txn.currency") != s.currency:
        return False
    return True


def _in_effect(c: CompiledRule, rec: dict) -> bool:
    eff = c.rule.effective
    ts: datetime = rec["txn.ts"]
    if ts < datetime.combine(eff.from_, time.min):
        return False
    return eff.to is None or ts < datetime.combine(eff.to, time.min)


def _compare(op: str, a, b) -> bool:
    if a is None:
        return False
    return {">=": a >= b, ">": a > b, "<=": a <= b, "<": a < b, "==": a == b, "!=": a != b}[op]


def evaluate_rule(c: CompiledRule, records: list[dict]) -> dict[str, bool]:
    """Return {txn.id: fires} for every record."""
    with localcontext() as ctx:
        ctx.prec = 60  # exact for every value the numeric-safety limits allow
        return _evaluate(c, records)


def _evaluate(c: CompiledRule, records: list[dict]) -> dict[str, bool]:
    matched = [_scope_ok(c, r) and bool(eval_expr(c.when_ast, r)) for r in records]
    agg = c.rule.aggregate
    if agg is None:
        return {r["txn.id"]: m and _in_effect(c, r) for r, m in zip(records, matched, strict=True)}

    groups: dict[tuple, list[int]] = {}
    for idx, r in enumerate(records):
        groups.setdefault(tuple(r.get(g) for g in agg.group_by), []).append(idx)

    out: dict[str, bool] = {}
    for idxs in groups.values():
        for i in idxs:
            t = records[i]
            if not (matched[i] and _in_effect(c, t)):
                out[t["txn.id"]] = False
                continue
            lo = t["txn.ts"] - c.window
            window = [
                j for j in idxs if matched[j] and lo <= records[j]["txn.ts"] <= t["txn.ts"]
            ]
            out[t["txn.id"]] = _compare(agg.op, _aggregate(agg, records, window), c.agg_value)
    return out


def _aggregate(agg, records: list[dict], window: list[int]):
    if agg.fn == "count" and agg.field is None:
        return len(window)
    vals = [records[j].get(agg.field) for j in window]
    vals = [v for v in vals if v is not None]
    if agg.fn == "count":
        return len(vals)
    if agg.fn == "count_distinct":
        return len(set(vals))
    if not vals:
        return None
    if agg.fn == "sum":
        return sum((Decimal(v) for v in vals), Decimal(0))
    return min(vals) if agg.fn == "min" else max(vals)
