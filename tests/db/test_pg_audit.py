"""P1.5 against real PostgreSQL: chaining, concurrency, DB-level fork protection, and tamper detection."""
import threading
from datetime import UTC, datetime

import psycopg
import pytest

from services.contracts import errors
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.models import AuditEvent
from services.registry.audit_pg import PostgresAuditLog


def ev(n=0, **kw) -> AuditEvent:
    base = dict(ts=datetime(2027, 3, 1, 10, 0, n, 654321, tzinfo=UTC), actor="agent", actor_role="maker",
                case_id="case-1", action="case.received", object_ref=f"circular:CIR-{n}",
                detail={"n": n, "s": "é☃", "nested": {"l": [1, None, True]}})
    base.update(kw)
    return AuditEvent.model_validate(base)


@pytest.fixture
def log(db, pg_url, schema):
    lg = PostgresAuditLog(pg_url, schema=schema)
    yield lg
    lg.close()


def test_postgres_and_memory_logs_give_identical_hashes(log):
    mem = InMemoryAuditLog()
    for i in range(4):
        assert log.append(ev(i)) == mem.append(ev(i))
    assert log.head() == mem.head()
    assert log.verify().ok and log.verify().count == 4 and log.verify(log.head()).ok


def test_empty_log_verifies(log):
    assert log.verify().ok and log.head() is None


def test_concurrent_appends_stay_one_chain(log):
    def work(k):
        for i in range(8):
            log.append(ev(k * 10 + i))
    ts = [threading.Thread(target=work, args=(k,)) for k in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    r = log.verify()
    assert r.ok and r.count == 32


def _tamper(db, sql, *args):
    db.execute("ALTER TABLE audit_event DISABLE TRIGGER USER")  # what a table owner can do (P1.2 item 2)
    try:
        db.execute(sql, args)
    finally:
        db.execute("ALTER TABLE audit_event ENABLE TRIGGER USER")


@pytest.mark.parametrize("sql", [
    "UPDATE audit_event SET actor = 'mallory' WHERE seq = (SELECT seq FROM audit_event ORDER BY seq OFFSET 2 LIMIT 1)",
    "UPDATE audit_event SET detail = '{\"n\": 99}' WHERE seq = (SELECT min(seq) FROM audit_event)",
    "UPDATE audit_event SET ts = ts + interval '1 microsecond' WHERE seq = (SELECT max(seq) FROM audit_event)",
    "DELETE FROM audit_event WHERE seq = (SELECT seq FROM audit_event ORDER BY seq OFFSET 1 LIMIT 1)",
    "DELETE FROM audit_event WHERE seq = (SELECT min(seq) FROM audit_event)",
    "UPDATE audit_event SET event_hash = NULL WHERE seq = (SELECT max(seq) FROM audit_event)",
])
def test_tampering_by_the_table_owner_is_detected(log, db, sql):
    for i in range(5):
        log.append(ev(i))
    assert log.verify().ok
    _tamper(db, sql)
    r = log.verify()
    assert not r.ok and r.first_bad_seq is not None


def test_tail_deletion_needs_the_anchored_head(log, db):
    for i in range(3):
        log.append(ev(i))
    anchor = log.head()
    _tamper(db, "DELETE FROM audit_event WHERE seq = (SELECT max(seq) FROM audit_event)")
    assert log.verify().ok and not log.verify(anchor).ok


def test_normal_roles_cannot_update_or_delete(log, db):
    log.append(ev(1))
    for sql in ("UPDATE audit_event SET actor = 'x'", "DELETE FROM audit_event", "TRUNCATE audit_event"):
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute(sql)


def test_database_refuses_a_forked_or_unhashed_insert(log, db):
    log.append(ev(1))
    ins = ("INSERT INTO audit_event (ts, actor, actor_role, action, object_ref, prev_hash, event_hash) "
           "VALUES (now(), 'a', 'r', 'case.received', 'circular:X', %s, %s)")
    good = "sha256:" + "c" * 64
    with pytest.raises(psycopg.errors.RaiseException):
        db.execute(ins, (None, good))                 # forks the chain at the start
    with pytest.raises(psycopg.errors.RaiseException):
        db.execute(ins, ("sha256:" + "d" * 64, good))  # wrong predecessor
    with pytest.raises(psycopg.errors.RaiseException):
        db.execute(ins, (log.head(), None))            # no hash
    assert log.verify().ok and log.verify().count == 1


def test_hand_inserted_row_with_a_wrong_hash_passes_the_trigger_but_not_the_verifier(log, db):
    log.append(ev(1))
    db.execute("INSERT INTO audit_event (ts, actor, actor_role, action, object_ref, prev_hash, event_hash) "
               "VALUES (now(), 'a', 'r', 'case.received', 'circular:X', %s, %s)", (log.head(), "sha256:" + "c" * 64))
    r = log.verify()
    assert not r.ok and "edited" in r.reason


def test_bad_events_are_rejected_before_the_database(log):
    with pytest.raises(ValueError):
        log.append(ev(1, detail={"token": "abc"}))
    assert log.head() is None


def test_nul_character_is_a_schema_failure_and_leaves_the_chain_intact(log):
    log.append(ev(1))
    with pytest.raises((errors.SchemaFailure, ValueError)):
        log.append(ev(2, object_ref="circular:a\x00b"))
    assert log.verify().ok and log.verify().count == 1


def test_connection_failure_does_not_echo_the_url():
    with pytest.raises(RuntimeError) as e:
        PostgresAuditLog("postgresql://u:SECRETPW@127.0.0.1:1/x")
    assert "SECRETPW" not in str(e.value)


def test_repeatable_read_writer_cannot_fork_the_chain(log, db, pg_url, schema):
    """Guardian M1: under REPEATABLE READ two writers used to both continue from the same head."""
    log.append(ev(1))
    head = log.head()
    ins = ("INSERT INTO audit_event (ts, actor, actor_role, action, object_ref, prev_hash, event_hash) "
           "VALUES (now(), 'a', 'r', 'case.received', 'circular:X', %s, %s)")
    opts = f"-csearch_path={schema},public"
    with psycopg.connect(pg_url, options=opts) as c1, psycopg.connect(pg_url, options=opts) as c2:
        for c in (c1, c2):
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.execute("SELECT count(*) FROM audit_event")
        with pytest.raises(psycopg.errors.RaiseException):
            c1.execute(ins, (head, "sha256:" + "a" * 64))
    assert log.verify().ok and log.verify().count == 1


def test_unique_index_allows_only_one_successor_per_prev_hash(log, db):
    log.append(ev(1))
    db.execute("ALTER TABLE audit_event DISABLE TRIGGER audit_event_chain")  # owner-level: the index must still hold
    ins = ("INSERT INTO audit_event (ts, actor, actor_role, action, object_ref, prev_hash, event_hash) "
           "VALUES (now(), 'a', 'r', 'case.received', 'circular:X', %s, %s)")
    prev_of_last = log.head()
    db.execute(ins, (prev_of_last, "sha256:" + "a" * 64))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(ins, (prev_of_last, "sha256:" + "c" * 64))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(ins, (None, "sha256:" + "d" * 64))  # a second genesis event


def test_recent_returns_the_newest_events_of_a_case_oldest_first(pg_url, schema, db):
    """The API's /audit on Postgres (it used to 500: only the in-memory log had `events`)."""
    from datetime import UTC, datetime

    from services.contracts.models import AuditEvent
    from services.registry.audit_pg import PostgresAuditLog
    log = PostgresAuditLog(pg_url, schema=schema)
    try:
        for i, case in enumerate(["c1", "c2", "c1", "c1"]):
            log.append(AuditEvent(ts=datetime.now(UTC), actor="svc:t", actor_role="governance", case_id=case,
                                  action="stage.rollout_note", object_ref=f"case:{case}", detail={"n": i}))
        assert [e.detail["n"] for e in log.recent("c1")] == [0, 2, 3]
        assert [e.detail["n"] for e in log.recent("c1", limit=2)] == [2, 3]
        assert len(log.recent()) == 4 and log.recent("nobody") == []
    finally:
        log.close()
