"""RuleService (ICD-3) over the DSL: validate (with lint), diff (with conflicts) and backtest."""
from __future__ import annotations

from pydantic import ValidationError

from services.contracts import errors
from services.contracts.models import Diagnostic, ImpactReport, RuleDiff, RuleRef, ValidationReport

from .diff import changed_fields, find_conflicts, semantic_summary
from .dsl.canonical import rule_hash
from .dsl.schema import CompiledRule, validate_rule
from .lint import lint_against, lint_rule


class LocalRuleService:
    """`existing`: the rules already in the registry, used for the overlap, shadowing, duplicate and conflict checks.
    `registry` (get_rule_version) is needed by diff; `backtester` by backtest."""

    def __init__(self, existing: list[CompiledRule] | None = None, registry=None, backtester=None):
        self._existing = list(existing or [])
        self._registry = registry
        self._backtester = backtester

    def validate(self, rule: dict) -> ValidationReport:
        try:
            compiled = validate_rule(rule)
        except ValidationError as e:
            diags = [Diagnostic(code="SCHEMA_INVALID", severity="error", message=str(err["msg"])[:300],
                                path="/" + "/".join(str(p) for p in err["loc"]))
                     for err in e.errors()[:20]]
            return ValidationReport(ok=False, diagnostics=diags)
        except (ValueError, TypeError) as e:
            return ValidationReport(ok=False, diagnostics=[
                Diagnostic(code="RULE_INVALID", severity="error", message=str(e)[:300])])
        lint = lint_rule(compiled) + lint_against(compiled, self._existing)
        ok = not any(d.severity == "error" for d in lint)  # an unreachable rule is blocked, other findings are advice
        return ValidationReport(ok=ok, rule_hash=rule_hash(compiled), lint=lint)

    def _pinned(self, ref: RuleRef) -> CompiledRule:
        if self._registry is None:
            raise ValueError("a registry is needed to diff rules by reference")
        compiled = validate_rule(self._registry.get_rule_version(ref))
        if rule_hash(compiled) != ref.rule_hash:
            raise errors.Conflict(f"rule content does not match the pinned hash {ref.rule_hash}")
        return compiled

    def diff(self, a: RuleRef, b: RuleRef) -> RuleDiff:
        ca, cb = self._pinned(a), self._pinned(b)
        return RuleDiff(before=a, after=b, changed_fields=changed_fields(ca, cb),
                        semantic_summary=semantic_summary(ca, cb), conflicts=find_conflicts(cb, self._existing))

    def backtest(self, ref: RuleRef, snapshot_id: str) -> ImpactReport:
        if self._backtester is None:
            raise ValueError("a backtester is needed to backtest")
        return self._backtester.backtest(ref, snapshot_id)
