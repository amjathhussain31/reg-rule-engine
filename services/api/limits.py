"""What a drafted rule does right at its limits: for each numeric threshold in the rule (amount > 15000) the amounts
just below, on and just above it, against the values of one categorical field. Each cell is the REAL reference
evaluator's answer for a made-up record; nothing here is a model's opinion and nothing says what the answer SHOULD be:
the reviewer compares it with the clause. Single-record rules only: a rule that counts over a time window has no
single-record limit."""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from itertools import product

from services.rules.dsl import ast as A
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.fields import FIELDS, T
from services.rules.dsl.schema import validate_rule

NUMERIC = ("txn.amount", "account.age_days")                      # fields a limit can be on
COLUMN_PREFERENCE = ("txn.purpose", "txn.channel", "customer.segment", "txn.type", "txn.auth", "txn.country",
                     "customer.risk", "txn.mandate")
MAX_THRESHOLDS = 5
OTHER = "(other value)"


def _walk(node):
    yield node
    for ch in A.children(node):
        yield from _walk(ch)


def thresholds(ast) -> dict[str, set[Decimal]]:
    """Numeric literals compared DIRECTLY with a numeric field (arithmetic around the field is not interpreted)."""
    out: dict[str, set[Decimal]] = {}
    for n in _walk(ast):
        pairs = []
        if isinstance(n, A.Cmp):
            pairs = [(n.left, n.right), (n.right, n.left)]
        elif isinstance(n, A.Between):
            pairs = [(n.x, n.lo), (n.x, n.hi)]
        for f, lit in pairs:
            if (isinstance(f, A.Field) and f.name in NUMERIC and isinstance(lit, A.Lit)
                    and isinstance(lit.value, Decimal)):
                out.setdefault(f.name, set()).add(lit.value)
    return out


def string_values(ast) -> dict[str, set[str]]:
    """String literals each string field is compared with (==, !=, in)."""
    out: dict[str, set[str]] = {}
    for n in _walk(ast):
        pairs = []
        if isinstance(n, A.Cmp):
            pairs = [(n.left, n.right), (n.right, n.left)]
        elif isinstance(n, A.In):
            pairs = [(n.x, i) for i in n.items]
        for f, lit in pairs:
            if (isinstance(f, A.Field) and FIELDS[f.name].type == T.STR and isinstance(lit, A.Lit)
                    and isinstance(lit.value, str)):
                out.setdefault(f.name, set()).add(lit.value)
    return out


def _mentioned_string_fields(ast) -> list[str]:
    return sorted({n.name for n in _walk(ast) if isinstance(n, A.Field) and FIELDS[n.name].type == T.STR
                   and n.name not in ("txn.id", "customer_id", "account_id", "txn.currency")})


def _record(base: dict, i: int) -> dict:
    return {**base, "txn.id": f"limit-{i}"}


def limits_grid(rule: dict) -> dict:
    c = validate_rule(rule)
    if c.rule.aggregate is not None:
        return {"supported": False, "reason": "This rule counts or sums over a time window, so it has no single-record "
                                              "limit to test. See the backtest instead."}
    th = thresholds(c.when_ast)
    num = next((f for f in NUMERIC if th.get(f)), None)
    if num is not None and len(th[num]) > MAX_THRESHOLDS:
        return {"supported": False, "reason": f"More than {MAX_THRESHOLDS} limits in one rule: too many to tabulate."}
    lits = string_values(c.when_ast)
    strs = _mentioned_string_fields(c.when_ast)
    col = next((f for f in COLUMN_PREFERENCE if f in strs), None)

    scope = c.rule.scope
    ts = datetime.combine(c.rule.effective.from_, time(12, 0))
    base = {"txn.id": "x", "txn.ts": ts, "txn.type": "payment", "txn.amount": Decimal("1"),
            "txn.currency": scope.currency or "INR", "txn.channel": (scope.channels or ["upi"])[0], "txn.country": "IN",
            "customer_id": "C1", "account_id": "A1", "customer.segment": (scope.segments or ["retail"])[0],
            "customer.risk": "low", "account.age_days": 365, "txn.mandate": None, "txn.auth": None, "txn.purpose": None}

    def candidates(field: str) -> list:
        vals = sorted(lits.get(field, set())) + [OTHER]
        return vals + ([None] if FIELDS[field].nullable else [])

    # the other categorical fields are held at the first combination that makes the rule fire at a large amount
    top = (max(th[num]) * 10 + 1000) if num else None
    others = [f for f in strs if f != col]
    context: dict[str, str | None] = {}
    probe = {**base, **({num: top} if num else {})}
    if col:
        probe[col] = sorted(lits.get(col, {OTHER}))[0]
    for combo in product(*[candidates(f) for f in others]):
        r = {**probe, **dict(zip(others, combo, strict=True))}
        if evaluate_rule(c, [_record(r, 0)])["limit-0"]:
            context = dict(zip(others, combo, strict=True))
            break
    else:
        context = {f: candidates(f)[0] for f in others}

    rows_v: list[Decimal | None]
    if num:
        step = Decimal(1)
        rows_v = sorted({t + d for t in th[num] for d in (-step, Decimal(0), step)})
    else:
        rows_v = [None]
    cols_v = candidates(col) if col else [None]

    records, index = [], {}
    for ri, rv in enumerate(rows_v):
        for ci, cv in enumerate(cols_v):
            r = {**base, **context}
            if num:
                r[num] = rv
            if col:
                r[col] = cv
            for f in (*context, *([col] if col else [])):
                if r[f] == OTHER:
                    r[f] = "other"
            index[(ri, ci)] = len(records)
            records.append(_record(r, len(records)))
    res = evaluate_rule(c, records)
    cells = [[bool(res[records[index[(ri, ci)]]["txn.id"]]) for ci in range(len(cols_v))] for ri in range(len(rows_v))]
    return {
        "supported": True, "row_field": num, "column_field": col,
        "rows": [None if v is None else format(v.normalize(), "f") for v in rows_v],
        "columns": [{"label": "missing (no value)" if v is None else v, "value": v} for v in cols_v],
        "cells": cells,
        "held": {k: ("missing" if v is None else ("other" if v == OTHER else v)) for k, v in context.items()},
        "note": "made-up records, evaluated by the reference evaluator; one unit either side of each limit",
    }
