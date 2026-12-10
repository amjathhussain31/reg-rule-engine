"""Backtestability and impact guardrails (P2.5, Master Context 10.3).

Two jobs, both deterministic code:
1. Work out which data fields a rule needs and refuse to backtest when the snapshot lacks one (`Unbacktestable`:
   a human decides, nothing is silently approved).
2. Turn an impact result into guardrail flags. Flags never approve or reject anything; they block automatic promotion
   and force an explicit acknowledgement (gate, P7.1). The thresholds below are the spec's assumptions [A].
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from services.contracts import errors
from services.contracts.models import SegmentStat

from .dsl import ast as A
from .dsl.schema import CompiledRule

VOLUME_EXCEEDS_BASELINE = "ALERT_VOLUME_EXCEEDS_BASELINE"
ZERO_FIRES = "ZERO_FIRES"
EMPTY_SNAPSHOT = "EMPTY_SNAPSHOT"
NOT_CROSS_CHECKED = "NOT_CROSS_CHECKED"  # the Python evaluator did not re-check this (snapshot too large)
SEGMENT_PREFIX = "SEGMENT_DISPROPORTIONATE:"


@dataclass(frozen=True)
class GuardrailConfig:
    """[A] assumptions from section 10.3; the owner sets the real values."""

    volume_multiple: Decimal = Decimal("3")  # fires above this multiple of the current rule's fires
    segment_skew: Decimal = Decimal("2")  # a segment's share of fires above this multiple of its share of records
    min_segment_records: int = 50  # smaller segments are too noisy to judge


def segment_flag(segment: str) -> str:
    return f"{SEGMENT_PREFIX}{segment}"


def _fields_in(node) -> set[str]:
    if isinstance(node, A.Field):
        return {node.name}
    out: set[str] = set()
    for child in A.children(node):
        out |= _fields_in(child)
    return out


def expression_fields(compiled: CompiledRule) -> list[str]:
    """Fields the rule's `when` expression reads (not grouping or counting). A masked identifier here cannot be
    evaluated honestly: `customer_id == 'C1'` is simply false against an HMAC token."""
    return sorted(_fields_in(compiled.when_ast))


def assert_no_masked_identifier_tests(compiled: CompiledRule, masked_fields: Iterable[str]) -> None:
    """Raises `Unbacktestable` instead of quietly returning a wrong answer on masked data."""
    bad = sorted(set(expression_fields(compiled)) & set(masked_fields))
    if bad:
        raise errors.Unbacktestable(
            f"UNBACKTESTABLE: the rule tests masked identifier(s) {', '.join(bad)}; masked data cannot answer that "
            "(grouping and counting on identifiers is fine, comparing them is not)")


def required_fields(compiled: CompiledRule) -> list[str]:
    """Every data field the rule reads: its expression, scope, aggregate field and grouping, plus the two every
    evaluation needs (the row id and the timestamp used for the effective date and windows)."""
    rule = compiled.rule
    need = {"txn.id", "txn.ts"} | _fields_in(compiled.when_ast)
    if rule.scope.segments:
        need.add("customer.segment")
    if rule.scope.channels:
        need.add("txn.channel")
    if rule.scope.currency:
        need.add("txn.currency")
    if rule.aggregate is not None:
        need.update(rule.aggregate.group_by)
        if rule.aggregate.field:
            need.add(rule.aggregate.field)
    return sorted(need)


def missing_fields(required: Iterable[str], available: Iterable[str]) -> list[str]:
    have = set(available)
    return sorted(set(required) - have)


def assert_backtestable(required: Iterable[str], available: Iterable[str]) -> None:
    """Raises `Unbacktestable` naming the missing fields."""
    missing = missing_fields(required, available)
    if missing:
        raise errors.Unbacktestable(f"UNBACKTESTABLE: the snapshot lacks required field(s): {', '.join(missing)}")


def evaluate_guardrails(*, records: int, fires: int, segments: Sequence[SegmentStat], baseline_fires: int | None,
                        config: GuardrailConfig) -> list[str]:
    """Sorted, deterministic flag list. `baseline_fires` is the current rule's fires on the same snapshot (None when
    there is no current rule: a new rule has no baseline to exceed)."""
    flags: set[str] = set()
    if records == 0:
        flags.add(EMPTY_SNAPSHOT)
        return sorted(flags)
    if fires == 0:
        flags.add(ZERO_FIRES)
    if baseline_fires is not None and Decimal(fires) > config.volume_multiple * baseline_fires:
        flags.add(VOLUME_EXCEEDS_BASELINE)
    if fires > 0:
        for s in segments:
            if s.records < config.min_segment_records:
                continue
            # (s.fires / fires) > skew * (s.records / records), cross-multiplied to stay exact
            if Decimal(s.fires) * records > config.segment_skew * s.records * fires:
                flags.add(segment_flag(s.segment))
    return sorted(flags)
