"""RuleService (ICD-3) over the DSL: validate with lint now; diff and backtest are added in P2.2."""
from __future__ import annotations

from pydantic import ValidationError

from services.contracts.models import Diagnostic, ValidationReport

from .dsl.canonical import rule_hash
from .dsl.schema import CompiledRule, validate_rule
from .lint import lint_against, lint_rule


class LocalRuleService:
    """`existing`: the rules already in the registry, used for the overlap, shadowing and duplicate checks."""

    def __init__(self, existing: list[CompiledRule] | None = None):
        self._existing = list(existing or [])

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
