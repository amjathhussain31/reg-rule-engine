"""Allow-listed field schema for DSL v1.

Every field an expression or aggregate may reference is declared here. Anything
else is rejected at validation time. The SQL compiler and the Python reference
evaluator both read this single table, so they cannot drift on field names.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class T(StrEnum):
    STR = "str"
    NUM = "num"
    BOOL = "bool"
    TS = "ts"


@dataclass(frozen=True)
class FieldDef:
    name: str  # name used in the DSL
    column: str  # column name in the `txns` table
    type: T
    nullable: bool
    groupable: bool = False
    expr_usable: bool = True


_FIELDS = [
    FieldDef("txn.id", "txn_id", T.STR, False),
    FieldDef("txn.ts", "ts", T.TS, False, expr_usable=False),
    FieldDef("txn.type", "txn_type", T.STR, False, groupable=True),
    FieldDef("txn.amount", "txn_amount", T.NUM, True),
    FieldDef("txn.currency", "txn_currency", T.STR, False),
    FieldDef("txn.channel", "txn_channel", T.STR, True, groupable=True),
    FieldDef("txn.country", "txn_country", T.STR, True, groupable=True),
    FieldDef("customer_id", "customer_id", T.STR, False, groupable=True),
    FieldDef("account_id", "account_id", T.STR, False, groupable=True),
    FieldDef("customer.segment", "customer_segment", T.STR, False, groupable=True),
    FieldDef("customer.risk", "customer_risk", T.STR, True),
    FieldDef("account.age_days", "account_age_days", T.NUM, True),
    # P5.5 (RBI e-mandate framework): recurring-payment facts. Strings, so both evaluators treat them exactly like the
    # other string fields. mandate: 'recurring' or NULL; auth: 'afa' or 'none'; purpose: 'insurance',
    # 'mutual_fund', 'card_bill', 'retail', ...
    FieldDef("txn.mandate", "txn_mandate", T.STR, True, groupable=True),
    FieldDef("txn.auth", "txn_auth", T.STR, True, groupable=True),
    FieldDef("txn.purpose", "txn_purpose", T.STR, True, groupable=True),
]

FIELDS: dict[str, FieldDef] = {f.name: f for f in _FIELDS}
TABLE = "txns"

# Hard limits (section 29.4)
MAX_EXPR_DEPTH = 20
MAX_EXPR_NODES = 200
MAX_EXPR_CHARS = 2000
MAX_WINDOW_DAYS = 90

# Numeric safety (DSL v1). DuckDB DECIMAL arithmetic keeps a fixed 18-digit width and
# errors on overflow, so the DSL bounds what it can express and the data contract
# bounds what it is applied to. Violations are rejected at validation or load time.
MAX_LITERAL_DIGITS = 12  # significant digits in a numeric literal
MAX_LITERAL_SCALE = 4  # digits after the decimal point
MAX_MULTIPLIER = 100  # |literal| allowed as a multiplication operand
MAX_ARITH_OPS = 6  # + - * operators per expression
MAX_ABS_AMOUNT = 10**9  # data contract: |txn.amount| < 1e9
MAX_ABS_INT_FIELD = 10**6  # data contract: |account.age_days| <= 1e6
