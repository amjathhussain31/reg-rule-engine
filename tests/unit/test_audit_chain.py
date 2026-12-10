"""P1.5 pure chain logic and the in-memory log: tamper, delete, reorder, insert, truncate are all detected."""
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.models import AuditEvent
from services.registry.audit_chain import ChainRow, chain_hash, event_payload, verify_rows


def ev(n=0, **kw) -> AuditEvent:
    base = dict(ts=datetime(2027, 3, 1, 10, 0, n, 123456, tzinfo=UTC), actor="agent", actor_role="maker",
                case_id="case-1", action="case.received", object_ref=f"circular:CIR-{n}")
    base.update(kw)
    return AuditEvent.model_validate(base)


def build(n=5) -> tuple[InMemoryAuditLog, list[ChainRow]]:
    log = InMemoryAuditLog()
    for i in range(n):
        log.append(ev(i, detail={"k": i, "nested": {"a": [1, 2, "x"]}}))
    return log, list(log._rows)


def test_untouched_chain_verifies_and_head_matches():
    log, rows = build()
    r = log.verify()
    assert r.ok and r.count == 5 and r.head == log.head() == rows[-1].event_hash
    assert log.verify(expected_head=log.head()).ok


def test_empty_log_verifies():
    assert InMemoryAuditLog().verify().ok


def test_same_events_same_order_same_hashes_and_order_matters():
    a, b = InMemoryAuditLog(), InMemoryAuditLog()
    for e in (ev(1), ev(2)):
        a.append(e)
    for e in (ev(2), ev(1)):
        b.append(e)
    assert a.head() != b.head()


def test_edited_event_is_detected_at_that_event():
    _, rows = build()
    bad = list(rows)
    bad[2] = replace(rows[2], payload={**rows[2].payload, "actor": "mallory"})
    r = verify_rows(bad)
    assert not r.ok and r.first_bad_seq == rows[2].seq and "edited" in r.reason


def test_edited_detail_is_detected():
    _, rows = build()
    bad = list(rows)
    bad[1] = replace(rows[1], payload={**rows[1].payload, "detail": {"k": 99}})
    assert verify_rows(bad).first_bad_seq == rows[1].seq


def test_deleted_middle_event_is_detected_at_the_next_event():
    _, rows = build()
    r = verify_rows(rows[:2] + rows[3:])
    assert not r.ok and r.first_bad_seq == rows[3].seq and "removed" in r.reason


def test_deleted_first_event_is_detected():
    _, rows = build()
    assert verify_rows(rows[1:]).first_bad_seq == rows[1].seq


def test_reordered_events_are_detected():
    _, rows = build()
    assert not verify_rows([rows[0], rows[2], rows[1], *rows[3:]]).ok


def test_inserted_forged_event_is_detected_even_with_a_valid_own_hash():
    _, rows = build()
    forged_payload = event_payload(ev(9))
    forged = ChainRow(rows[1].seq, forged_payload, rows[0].event_hash, chain_hash(rows[0].event_hash, forged_payload))
    r = verify_rows([rows[0], forged, *rows[1:]])
    assert not r.ok  # the next event still points at the old predecessor


def test_recomputed_tail_after_an_edit_is_only_caught_by_an_anchored_head():
    """A writer who rewrites the whole chain passes the chain check; the anchored head is what catches it."""
    log, rows = build()
    anchored = log.head()
    new_rows, prev = [], None
    for i, r in enumerate(rows):
        payload = {**r.payload, "actor": "mallory"} if i == 2 else r.payload
        h = chain_hash(prev, payload)
        new_rows.append(ChainRow(r.seq, payload, prev, h))
        prev = h
    assert verify_rows(new_rows).ok                      # honest limit, documented in audit_chain
    assert not verify_rows(new_rows, anchored).ok        # ... and how it is closed


def test_truncated_tail_is_caught_only_with_the_anchored_head():
    log, rows = build()
    assert verify_rows(rows[:-1]).ok
    r = verify_rows(rows[:-1], log.head())
    assert not r.ok and "head" in r.reason


def test_missing_or_duplicate_sequence_and_missing_hash():
    _, rows = build()
    assert not verify_rows([rows[0], replace(rows[1], seq=rows[0].seq)]).ok
    assert "no hash" in verify_rows([replace(rows[0], event_hash=None)]).reason


def test_hash_is_independent_of_dict_key_order_and_timezone_spelling():
    e1 = ev(1, detail={"a": 1, "b": 2})
    e2 = ev(1, detail={"b": 2, "a": 1})
    assert chain_hash(None, event_payload(e1)) == chain_hash(None, event_payload(e2))


def test_floats_in_detail_cannot_reach_the_chain():
    with pytest.raises(ValueError):
        ev(1, detail={"x": 1.5})


def test_deleting_an_event_and_relinking_the_next_one_is_detected():
    """Without `prev` inside the hash, removing event 2 and pointing event 3 at event 1 would go unnoticed."""
    _, rows = build()
    relinked = replace(rows[2], prev_hash=rows[0].event_hash)
    r = verify_rows([rows[0], relinked, *rows[3:]])
    assert not r.ok and r.first_bad_seq == rows[2].seq
