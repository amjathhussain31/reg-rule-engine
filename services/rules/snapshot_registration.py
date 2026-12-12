"""Snapshot creation and pinning as ONE step owned by one trusted component (P1.3 review M2, P6 blocker).

The pin is taken from the metadata that `create()` returned, never re-read from disk (no trust-on-first-use), and an
audit event records who pinned what. Only this function should hold the right to call `put_snapshot_pin`.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from services.contracts.models import AuditEvent, SnapshotPin
from services.registry.labels import Label

from .snapshot import ParquetSnapshotStore, SnapshotMeta


def create_and_pin(store: ParquetSnapshotStore, registry, snapshot_id: str, records: Sequence[dict], *, actor: str,
                   audit=None, synthetic: bool, label: Label | None = None, **create_kw) -> SnapshotMeta:
    meta = store.create(snapshot_id, records, synthetic=synthetic, label=label, **create_kw)
    registry.put_snapshot_pin(SnapshotPin(snapshot_id=meta.id, snapshot_hash=meta.hash, label=meta.label,
                                          synthetic=meta.synthetic, expires_at=meta.expires_at))
    if audit is not None:
        audit.append(AuditEvent(ts=datetime.now(UTC), actor=actor, actor_role="snapshot-registrar", case_id=None,
                                action="stage.snapshot_pinned", object_ref=meta.id,
                                after_hash=meta.hash, detail={"records_count": meta.records,
                                                              "synthetic": meta.synthetic}))
    return meta
