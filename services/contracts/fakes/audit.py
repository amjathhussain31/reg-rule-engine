"""In-memory `AuditLog` (ICD-8). Hash-chained exactly like the Postgres log (P1.5): same `chain_hash`, so the same
events in the same order give the same hashes in both."""
from __future__ import annotations

from services.contracts.models import AuditEvent
from services.registry.audit_chain import ChainRow, VerifyReport, chain_hash, event_payload, verify_rows


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._rows: list[ChainRow] = []

    def append(self, event: AuditEvent) -> str:
        # Re-validate: the nested `detail` dict can be edited after construction, which would skip the guard.
        checked = AuditEvent.model_validate(event.model_dump())
        payload = event_payload(checked)
        prev = self._rows[-1].event_hash if self._rows else None
        h = chain_hash(prev, payload)
        self._events.append(checked)
        self._rows.append(ChainRow(len(self._rows) + 1, payload, prev, h))
        return h

    def head(self) -> str | None:
        return self._rows[-1].event_hash if self._rows else None

    def verify(self, expected_head: str | None = None) -> VerifyReport:
        return verify_rows(self._rows, expected_head)

    def recent(self, case_id: str | None = None, limit: int = 500) -> list[AuditEvent]:
        return [e for e in self.events if case_id is None or e.case_id == case_id][-max(1, min(int(limit), 500)):]

    @property
    def events(self) -> list[AuditEvent]:
        """A copy: callers cannot edit or clear the log."""
        return [e.model_copy(deep=True) for e in self._events]
