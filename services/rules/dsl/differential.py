"""Differential harness: SQL (DuckDB) versus the Python reference evaluator.

Zero disagreements is the acceptance criterion for any compiler change.
"""
from __future__ import annotations

from dataclasses import dataclass

import duckdb
import pyarrow as pa

from .compile_sql import compile_to_sql
from .evaluate import evaluate_rule
from .fields import FIELDS, MAX_ABS_AMOUNT, MAX_ABS_INT_FIELD, TABLE, T
from .schema import CompiledRule


@dataclass(frozen=True)
class Mismatch:
    txn_id: str
    sql: bool
    python: bool


def _arrow_table(records: list[dict]) -> pa.Table:
    cols = {}
    for f in FIELDS.values():
        values = [r.get(f.name) for r in records]
        if f.name == "txn.ts":
            cols[f.column] = pa.array(values, type=pa.timestamp("us"))
        elif f.name == "txn.amount":
            assert all(v is None or abs(v) < MAX_ABS_AMOUNT for v in values), "amount outside data contract"
            cols[f.column] = pa.array(values, type=pa.decimal128(18, 2))
        elif f.type is T.NUM:
            assert all(v is None or abs(v) <= MAX_ABS_INT_FIELD for v in values), "integer field outside data contract"
            cols[f.column] = pa.array(values, type=pa.int64())
        else:
            for v in values:
                assert v is None or v.isascii(), "test data must be ASCII (lower/upper are ASCII-only in v1)"
            cols[f.column] = pa.array(values, type=pa.string())
    return pa.table(cols)


def load_connection(records: list[dict]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.register("txns_src", _arrow_table(records))
    con.execute(f"CREATE TABLE {TABLE} AS SELECT * FROM txns_src")
    return con


def run_sql(c: CompiledRule, con, sql: str | None = None) -> dict[str, bool]:
    rows = con.execute(sql or compile_to_sql(c)).fetchall()
    return {txn_id: bool(fires) for txn_id, fires in rows}


def diff_rule(c: CompiledRule, records: list[dict], con=None, sql: str | None = None) -> list[Mismatch]:
    con = con or load_connection(records)
    got_sql = run_sql(c, con, sql)
    got_py = evaluate_rule(c, records)
    assert got_sql.keys() == got_py.keys(), "evaluators returned different row sets"
    return [Mismatch(k, got_sql[k], got_py[k]) for k in got_sql if got_sql[k] != got_py[k]]
