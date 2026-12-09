"""Rule DSL v1: the Pydantic model is the source of truth; JSON Schema is generated from it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, field_validator, model_validator
from pydantic import Field as PField

from . import ast as A
from .check import check_expression
from .fields import FIELDS, MAX_WINDOW_DAYS, T
from .parser import parse_expression

RULE_ID_RE = r"^[A-Z][A-Z0-9]*(-[A-Z0-9]+)+$"
_DURATION_RE = re.compile(r"^(\d+)(m|h|d)$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Scope(_Strict):
    segments: list[str] | None = None
    channels: list[str] | None = None
    currency: str | None = None
    # Reserved: v1 windows are fixed-length durations, so no calendar-day boundary uses this yet.
    timezone: str = "UTC"

    @field_validator("segments", "channels")
    @classmethod
    def _non_empty(cls, v):
        if v is not None and (len(v) == 0 or any(not isinstance(s, str) or not s.isascii() for s in v)):
            raise ValueError("must be a non-empty list of ASCII strings")
        return v

    @field_validator("currency")
    @classmethod
    def _currency(cls, v):
        if v is not None and not re.fullmatch(r"[A-Z]{3}", v):
            raise ValueError("currency must be a three-letter upper-case code")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown timezone {v!r}") from e
        return v


class Aggregate(_Strict):
    fn: Literal["sum", "count", "min", "max", "count_distinct"]
    field: str | None = None
    over: str
    window: Literal["sliding"] = "sliding"  # 'tumbling' is reserved and rejected in v1
    group_by: list[str] = PField(min_length=1)
    op: Literal[">=", ">", "<=", "<", "==", "!="]
    value: StrictStr | StrictInt  # decimal string or integer; floats are rejected

    @model_validator(mode="after")
    def _check(self):
        if self.fn != "count" and self.field is None:
            raise ValueError(f"aggregate fn {self.fn!r} requires a field")
        if self.field is not None:
            f = FIELDS.get(self.field)
            if f is None or not f.expr_usable:
                raise ValueError(f"unknown aggregate field {self.field!r}")
            if self.fn in ("sum", "min", "max") and f.type is not T.NUM:
                raise ValueError(f"aggregate fn {self.fn!r} needs a numeric field")
        for g in self.group_by:
            f = FIELDS.get(g)
            if f is None or not f.groupable:
                raise ValueError(f"{g!r} cannot be used in group_by")
        if len(set(self.group_by)) != len(self.group_by):
            raise ValueError("group_by contains duplicates")
        parse_duration(self.over)
        v = parse_value(self.value)
        if self.fn in ("count", "count_distinct") and (v != v.to_integral_value() or v < 0):
            raise ValueError(f"{self.fn!r} compares against a non-negative integer")
        return self


class Action(_Strict):
    type: Literal["raise_alert"]
    queue: str = PField(min_length=1)
    severity: Literal["low", "medium", "high"]


class Effective(_Strict):
    from_: date = PField(alias="from")
    to: date | None = None  # exclusive end date, UTC

    @model_validator(mode="after")
    def _order(self):
        if self.to is not None and self.to <= self.from_:
            raise ValueError("effective.to must be after effective.from")
        return self


class Provenance(_Strict):
    circular: str = PField(min_length=1)
    clause: str = PField(min_length=1)
    obligation: str = PField(min_length=1)
    span_hash: str = PField(pattern=r"^sha256:")


class RuleV1(_Strict):
    dsl_version: Literal["1.0"]
    id: str = PField(pattern=RULE_ID_RE)
    version: int = PField(ge=1)
    status: Literal["draft", "approved", "shadow", "canary", "live", "retired", "rejected"]
    scope: Scope = PField(default_factory=Scope)
    when: str
    aggregate: Aggregate | None = None
    action: Action
    effective: Effective
    rationale: str = PField(min_length=1)
    provenance: Provenance


def parse_duration(text: str) -> timedelta:
    m = _DURATION_RE.fullmatch(text)
    if not m:
        raise ValueError(f"invalid duration {text!r}; use e.g. 30m, 24h, 7d")
    n, unit = int(m.group(1)), m.group(2)
    if n <= 0:
        raise ValueError("duration must be positive")
    td = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]
    if td > timedelta(days=MAX_WINDOW_DAYS):
        raise ValueError(f"window exceeds {MAX_WINDOW_DAYS} days")
    return td


def parse_value(v) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        raise ValueError("value must be a decimal string or an integer")
    try:
        d = Decimal(v) if isinstance(v, str) else Decimal(int(v))
    except InvalidOperation as e:
        raise ValueError(f"invalid decimal {v!r}") from e
    if not d.is_finite():
        raise ValueError("value must be finite")
    return d


@dataclass(frozen=True)
class CompiledRule:
    """A rule that passed every check, with parsed forms attached."""

    rule: RuleV1
    when_ast: object
    window: timedelta | None
    agg_value: Decimal | None


def validate_rule(data: dict | RuleV1) -> CompiledRule:
    """Full validation: schema, grammar, types, limits. Raises on any failure."""
    rule = data if isinstance(data, RuleV1) else RuleV1.model_validate(data)
    try:
        when_ast = parse_expression(rule.when)
        check_expression(when_ast, want=T.BOOL)
    except A.DSLError as e:
        raise ValueError(f"invalid 'when' expression: {e}") from e
    window = parse_duration(rule.aggregate.over) if rule.aggregate else None
    agg_value = parse_value(rule.aggregate.value) if rule.aggregate else None
    return CompiledRule(rule=rule, when_ast=when_ast, window=window, agg_value=agg_value)
