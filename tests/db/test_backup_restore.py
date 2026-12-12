"""P9.4 backup and restore drill: dump the schema with pg_dump, destroy it, restore with pg_restore, and prove that
the audit chain still verifies to the SAME head, the stored rule re-hashes to its pinned hash, lineage is intact and the
immutability triggers are back (an UPDATE on a rule version is still refused). Skips without pg_dump/pg_restore."""
import shutil
import subprocess

import psycopg
import pytest

from services.contracts.contract_tests.icd1 import make_circular, make_obligation, make_rule
from services.contracts.models import AuditEvent, CaseInfo, RuleRef
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry
from tests.db.test_pg_audit import ev

pytestmark = pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore")),
                                reason="pg_dump/pg_restore not installed")


def test_restore_gives_back_a_verifiable_chain_intact_lineage_and_working_triggers(db, pg_url, schema, tmp_path):
    reg = PostgresRegistry(pg_url, schema=schema)
    log = PostgresAuditLog(pg_url, schema=schema)
    reg.put_case(CaseInfo(id="case-1", requested_by="requester", author="agent"))
    reg.put_circular(make_circular())
    reg.put_obligations("case-1", [make_obligation()])
    ref = reg.put_rule_version(make_rule(), "case-1", "agent")
    for i in range(5):
        log.append(ev(i))
    head, count, lineage = log.head(), log.verify().count, reg.lineage(ref)
    reg.close()
    log.close()

    dump = tmp_path / "backup.dump"
    subprocess.run(["pg_dump", "-Fc", "-n", schema, "-f", str(dump), pg_url], check=True, capture_output=True)
    db.execute("SET lock_timeout = '10s'")
    db.execute(f'DROP SCHEMA "{schema}" CASCADE')                              # the disaster
    with pytest.raises(psycopg.errors.UndefinedTable):
        db.execute(f'SELECT 1 FROM "{schema}".circular')
    subprocess.run(["pg_restore", "--no-owner", "-d", pg_url, str(dump)], check=True, capture_output=True)

    reg2 = PostgresRegistry(pg_url, schema=schema)
    log2 = PostgresAuditLog(pg_url, schema=schema)
    try:
        assert log2.head() == head and log2.verify(head).ok and log2.verify().count == count
        assert reg2.lineage(RuleRef(**ref.model_dump())) == lineage
        assert reg2.get_rule_version(ref)["id"] == make_rule()["id"]            # re-hashed on read: tamper = error
        log2.append(AuditEvent.model_validate(ev(9).model_dump()))            # the chain keeps growing after restore
        assert log2.verify().ok and log2.verify().count == count + 1
    finally:
        reg2.close()
        log2.close()
    with pytest.raises(psycopg.errors.Error) as e:                              # immutability triggers came back
        db.execute(f'UPDATE "{schema}".rule_version SET version = version + 1')
    assert not isinstance(e.value, (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable)), e.value
