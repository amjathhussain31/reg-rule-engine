from datetime import UTC, datetime

from services.contracts import ids
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.models import AuditEvent


def ev(**kw) -> AuditEvent:
    base = dict(ts=datetime(2027, 3, 1, 10, tzinfo=UTC), actor="agent", actor_role="maker", case_id="case-1",
                action="case.received", object_ref="circular:CIR-1")
    base.update(kw)
    return AuditEvent.model_validate(base)


def test_append_returns_a_deterministic_event_hash_and_keeps_events():
    log = InMemoryAuditLog()
    h1 = log.append(ev())
    assert ids.is_hash(h1)
    assert InMemoryAuditLog().append(ev()) == h1  # deterministic
    assert log.append(ev(action="mapping.created")) != h1
    assert [e.action for e in log.events] == ["case.received", "mapping.created"]


def test_the_log_is_append_only_from_the_outside():
    log = InMemoryAuditLog()
    log.append(ev())
    snapshot = log.events
    snapshot.clear()  # a copy: clearing it must not clear the log
    assert len(log.events) == 1
