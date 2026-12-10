"""Hash-chained audit log (ICD-8, P1.5, invariant 3: full lineage that cannot be rewritten quietly).

Every event stores `prev_hash` (the `event_hash` of the event before it; NULL for the first) and
`event_hash = sha256(canonical({"v": 1, "prev": prev_hash, "event": <the event's fields>}))`. Editing, deleting or
reordering any event breaks every hash after it, and `verify_rows` names the first event that no longer fits.

Limits, stated plainly: (a) a writer who can rewrite the WHOLE table can recompute the whole chain, so the newest
`event_hash` (`head()`) must be copied somewhere the database owner cannot reach (a later P7/P9 task) and passed to
`verify(expected_head=...)`; without it, dropping the newest events is not detectable by the chain alone.
(b) The chain proves order and integrity, not that an event is true.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC

from services.contracts.models import AuditEvent

CHAIN_VERSION = 1


def event_payload(event: AuditEvent) -> dict:
    """The fields that are hashed, in a form that survives a database round trip (UTC microseconds, JSON detail)."""
    ts = event.ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {"ts": ts, "actor": event.actor, "actor_role": event.actor_role, "case_id": event.case_id,
            "action": event.action, "object_ref": event.object_ref, "before_hash": event.before_hash,
            "after_hash": event.after_hash, "detail": event.detail}


def chain_hash(prev_hash: str | None, payload: dict) -> str:
    body = json.dumps({"v": CHAIN_VERSION, "prev": prev_hash, "event": payload}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return "sha256:" + hashlib.sha256(body.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class ChainRow:
    seq: int
    payload: dict
    prev_hash: str | None
    event_hash: str | None


@dataclass(frozen=True)
class VerifyReport:
    ok: bool
    count: int
    head: str | None
    first_bad_seq: int | None = None
    reason: str = ""


def verify_rows(rows: Iterable[ChainRow], expected_head: str | None = None) -> VerifyReport:
    """Rows must come in `seq` order. Stops at the first problem."""
    prev: str | None = None
    count = 0
    last_seq = None
    for row in rows:
        if last_seq is not None and row.seq <= last_seq:
            return VerifyReport(False, count, prev, row.seq, "events are not in strictly increasing order")
        last_seq = row.seq
        if row.event_hash is None:
            return VerifyReport(False, count, prev, row.seq, "event has no hash")
        if row.prev_hash != prev:
            return VerifyReport(False, count, prev, row.seq, "prev_hash does not match the event before it "
                                "(an event was removed, inserted or reordered)")
        if chain_hash(row.prev_hash, row.payload) != row.event_hash:
            return VerifyReport(False, count, prev, row.seq, "event content does not match its hash (edited)")
        prev = row.event_hash
        count += 1
    if expected_head is not None and expected_head != prev:
        return VerifyReport(False, count, prev, None, "head differs from the anchored head (newest events removed "
                            "or the chain was rewritten)")
    return VerifyReport(True, count, prev)
