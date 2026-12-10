"""Error taxonomy (Master Context 27.4), mapped to Temporal ApplicationError types so retry policy is declarative.

`retry` is the policy the table in 27.4 gives: "no", "backoff" (Temporal retries with backoff) or "later" (the
workflow pauses the case and retries later; the activity itself is not retried and policy is never relaxed).
Messages must never carry document text, prompts or secrets (27.2).
"""
from __future__ import annotations

from typing import ClassVar, Literal


class ContractError(Exception):
    retry: ClassVar[Literal["no", "backoff", "later"]] = "no"

    @property
    def non_retryable(self) -> bool:
        """True unless Temporal itself should retry the activity (only `backoff`)."""
        return self.retry != "backoff"

    def to_application_error(self):
        from temporalio.exceptions import ApplicationError  # lazy: keep this package light

        return ApplicationError(str(self), type=type(self).__name__, non_retryable=self.non_retryable)


class SchemaFailure(ContractError):
    """A contract or rule failed schema validation."""


class GroundingFailure(ContractError):
    """An obligation is not grounded in a verbatim clause span (invariant 2)."""


class PolicyViolation(ContractError):
    """A policy (data class, gate, role) forbids the action."""


class PolicyUnavailable(ContractError):
    """The policy engine could not decide: pause and retry later; never relax policy."""

    retry = "later"


class TransientProviderError(ContractError):
    retry = "backoff"


class EvaluatorMismatch(ContractError):
    """The two evaluators disagree: indicates a compiler bug; stop the case."""


class Unbacktestable(ContractError):
    """Required fields are missing from the snapshot; flag in the pack for a human."""


class EngineUnsupported(ContractError):
    """The target engine cannot express the rule; adapters return UNSUPPORTED rather than approximate."""


class ApprovalInvalid(ContractError):
    """Missing, expired, replayed or mismatched approval token (invariant 4)."""


class NotFound(ContractError):
    pass


class Conflict(ContractError):
    pass


TAXONOMY: dict[str, type[ContractError]] = {
    c.__name__: c
    for c in (
        SchemaFailure, GroundingFailure, PolicyViolation, PolicyUnavailable, TransientProviderError,
        EvaluatorMismatch, Unbacktestable, EngineUnsupported, ApprovalInvalid, NotFound, Conflict,
    )
}


def from_type(name: str) -> type[ContractError]:
    """Map an ApplicationError type name back to its class. Raises KeyError for an unknown name."""
    return TAXONOMY[name]
