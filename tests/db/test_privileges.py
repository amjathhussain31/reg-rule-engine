"""P1.3 / P1.2 item 2: the runtime role cannot defeat the append-only triggers; the services still work as that role."""
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg import errors as pgerr

from services.contracts.models import AuditEvent, CaseInfo
from services.registry.audit_pg import PostgresAuditLog
from services.registry.labels import Label
from services.registry.postgres import PostgresRegistry

ROLE = "regengine_runtime"


@pytest.fixture
def rt(db, pg_url, schema):
    """A raw autocommit connection that runs as the runtime role inside the test schema."""
    conn = psycopg.connect(pg_url, autocommit=True, options=f"-csearch_path={schema},public -crole={ROLE}")
    yield conn
    conn.close()


@pytest.fixture
def seeded(db, pg_url, schema):
    reg = PostgresRegistry(pg_url, schema=schema, role=ROLE)
    reg.put_case(CaseInfo(id="case-1", requested_by="req", author="agent"))
    reg._pool.connection()  # noqa: B018 - pool is alive
    yield reg
    reg.close()


def test_the_role_is_not_a_superuser_and_owns_nothing(rt, schema):
    me = rt.execute("SELECT current_user, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user").fetchone()
    assert me == (ROLE, False, False, False, False)
    owned = rt.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = %s AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)",
                       (schema,)).fetchone()[0]
    assert owned == 0


@pytest.mark.parametrize("sql", [
    "UPDATE rule_version SET author = 'x'",
    "DELETE FROM rule_version",
    "TRUNCATE rule_version",
    "UPDATE audit_event SET actor = 'x'",
    "DELETE FROM audit_event",
    "TRUNCATE audit_event",
    "UPDATE case_record SET requested_by = 'x'",
    "UPDATE artifact_label SET artifact_id = 'x'",
    "DELETE FROM artifact_label",
    "ALTER TABLE audit_event DISABLE TRIGGER USER",
    "ALTER TABLE audit_event DISABLE TRIGGER ALL",
    "DROP TRIGGER audit_event_append_only ON audit_event",
    "CREATE OR REPLACE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
    "ALTER FUNCTION forbid_change() SET search_path = public",
    "DROP FUNCTION forbid_change() CASCADE",
    "CREATE TABLE evil (x int)",
    "CREATE FUNCTION evil() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "SET session_replication_role = replica",
    "SELECT * FROM alembic_version",
    "ALTER TABLE rule_version DISABLE TRIGGER USER",
])
def test_the_runtime_role_cannot_tamper_or_change_the_schema(rt, sql):
    with pytest.raises((pgerr.InsufficientPrivilege, pgerr.ObjectNotInPrerequisiteState)):
        rt.execute(sql)


def test_grant_by_the_runtime_role_has_no_effect(rt, db):
    rt.execute("GRANT ALL ON audit_event TO PUBLIC")   # PostgreSQL only warns when the grantor holds no grant option
    assert not db.execute("SELECT has_table_privilege('public', 'audit_event', 'UPDATE')").fetchone()[0]
    assert not db.execute("SELECT has_table_privilege('regengine_runtime', 'audit_event', 'UPDATE')").fetchone()[0]


def test_sequences_cannot_be_reset(rt):
    seq = rt.execute("SELECT pg_get_serial_sequence('audit_event', 'seq')").fetchone()[0]
    with pytest.raises(pgerr.InsufficientPrivilege):
        rt.execute("SELECT setval(%s, 1)", (seq,))


def test_every_table_is_readable_and_nothing_beyond_insert_is_granted_table_wide(db, schema):
    rows = db.execute(
        "SELECT c.relname, has_table_privilege(%s, c.oid, 'SELECT'), has_table_privilege(%s, c.oid, 'INSERT'), "
        "has_table_privilege(%s, c.oid, 'UPDATE'), has_table_privilege(%s, c.oid, 'DELETE'), "
        "has_table_privilege(%s, c.oid, 'TRUNCATE'), has_table_privilege(%s, c.oid, 'TRIGGER'), "
        "has_table_privilege(%s, c.oid, 'REFERENCES') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind = 'r' AND c.relname <> 'alembic_version'",
        (ROLE,) * 7 + (schema,)).fetchall()
    assert len(rows) >= 20
    for name, sel, ins, upd, dele, trunc, trig, ref in rows:
        assert sel and ins, f"{name}: the runtime role must read and insert (grant it in the migration that adds it)"
        assert not (upd or dele or trunc or trig or ref), f"{name}: table-wide privilege beyond SELECT/INSERT"


def test_label_raise_is_allowed_lowering_is_not_and_other_columns_are_untouchable(seeded, rt):
    seeded.put_circular(__import__("services.contracts.contract_tests.icd1", fromlist=["x"]).make_circular())
    cid = "circular:" + __import__("services.contracts.contract_tests.icd1", fromlist=["x"]).CIRCULAR_ID
    seeded.set_label(cid, Label.INTERNAL)
    assert seeded.label_of(cid) == Label.INTERNAL
    with pytest.raises(Exception, match="never go down|PolicyViolation|labels"):
        seeded.set_label(cid, Label.PUBLIC)
    with pytest.raises(pgerr.RaiseException):
        rt.execute("UPDATE artifact_label SET label = 'PUBLIC' WHERE artifact_id = %s", (cid,))
    with pytest.raises(pgerr.InsufficientPrivilege):
        rt.execute("UPDATE artifact_label SET artifact_id = 'x' WHERE artifact_id = %s", (cid,))


def test_business_unit_is_the_only_changeable_case_column(seeded, rt):
    rt.execute("UPDATE case_record SET business_unit = 'retail' WHERE case_id = 'case-1'")
    assert rt.execute("SELECT business_unit FROM case_record WHERE case_id = 'case-1'").fetchone()[0] == "retail"


def test_the_audit_chain_works_and_verifies_as_the_runtime_role(db, pg_url, schema):
    log = PostgresAuditLog(pg_url, schema=schema, role=ROLE)
    try:
        for i in range(3):
            log.append(AuditEvent.model_validate(dict(
                ts=datetime(2027, 3, 1, 10, 0, i, tzinfo=UTC), actor="a", actor_role="maker", case_id="case-1",
                action="case.received", object_ref=f"circular:CIR-{i}")))
        assert log.verify().ok and log.verify().count == 3
    finally:
        log.close()


def test_invalid_role_names_are_refused(pg_url):
    with pytest.raises(ValueError):
        PostgresRegistry(pg_url, role="x; DROP TABLE y")
    with pytest.raises(ValueError):
        PostgresAuditLog(pg_url, role="a b")
