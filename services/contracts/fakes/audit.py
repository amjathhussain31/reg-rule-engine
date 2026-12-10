"""In-memory `AuditLog` (ICD-8). Stores events and returns a deterministic event hash. The hash chain and its
verifier are P1.5."""
from __future__ import annotations

from services.contracts import ids
from services.contracts.models import AuditEvent


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    def append(self, event: AuditEvent) -> str:
        self._events.append(event.model_copy(deep=True))
        return ids.sha256_of(event.model_dump_json())

    @property
    def events(self) -> list[AuditEvent]:
        """A copy: callers cannot edit or clear the log."""
        return [e.model_copy(deep=True) for e in self._events]
