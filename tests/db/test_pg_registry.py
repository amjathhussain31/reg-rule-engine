"""Behaviour that belongs to the PostgreSQL Registry itself (the shared ICD-1 suite runs in tests/contracts)."""
from __future__ import annotations

import threading
from decimal import Decimal

import pytest

from services.contracts import errors
from services.contracts.contract_tests.icd1 import (
    CIRCULAR_ID,
    make_circular,
    make_obligation,
    make_rule,
)
from services.contracts.models import CaseInfo
from services.registry.labels import Label
from services.registry.postgres import PostgresRegistry


@pytest.fixture
def reg(db, pg_url, schema):
    r = PostgresRegistry(pg_url, schema=schema)
    r.put_case(CaseInfo(id="case-1", requested_by="requester", author="agent"))
    yield r
    r.close()


def seed(reg):
    reg.put_circular(make_circular())
    reg.put_obligations("case-1", [make_obligation()])
    return reg.put_rule_version(make_rule(), "case-1", "agent")


def test_jsonb_numbers_come_back_as_decimal_never_float(reg):
    with reg._pool.connection() as conn:
        row = conn.execute("""SELECT '{"a": 1.10, "b": [0.1, 2], "c": "1.10"}'::jsonb""").fetchone()[0]
    assert row["a"] == Decimal("1.10") and str(row["a"]) == "1.10"  # trailing zero and exactness kept
    assert row["b"][0] == Decimal("0.1") and isinstance(row["b"][1], int)
    assert row["c"] == "1.10"


def test_every_call_runs_under_read_committed(reg):
    seen = []
    reg._run(lambda cur: seen.append(cur.execute("SHOW transaction_isolation").fetchone()[0]))
    assert seen == ["read committed"]


def test_a_rule_changed_behind_the_registrys_back_is_refused_not_served(reg, db):
    ref = seed(reg)
    assert reg.get_rule_version(ref)["id"] == "AML-CTR-001"
    db.execute("ALTER TABLE rule_version DISABLE TRIGGER USER")  # what a table owner could do (P1.2 note: privileges)
    db.execute("UPDATE rule_version SET body = jsonb_set(body, '{aggregate,value}', '\"1.00\"')")
    db.execute("ALTER TABLE rule_version ENABLE TRIGGER USER")
    with pytest.raises(errors.Conflict, match="was changed"):
        reg.get_rule_version(ref)
    with pytest.raises(errors.Conflict):  # and nothing downstream is built on it
        reg.lineage(ref)


def test_the_stored_rule_hash_must_match_the_reference(reg):
    ref = seed(reg)
    with pytest.raises(errors.Conflict):
        reg.get_rule_version(ref.model_copy(update={"rule_hash": "sha256:" + "0" * 64}))


def test_a_failed_batch_leaves_nothing_behind(reg):
    reg.put_circular(make_circular())
    bad = make_obligation(id="OBL-0999", span_text="text that is not in the clause")
    with pytest.raises(errors.GroundingFailure):
        reg.put_obligations("case-1", [make_obligation(), bad])
    with pytest.raises(errors.NotFound):
        reg.get_obligations(["OBL-0142"])  # all or nothing


def test_concurrent_identical_puts_all_succeed_and_store_one_row(reg, db):
    reg.put_circular(make_circular())
    reg.put_obligations("case-1", [make_obligation()])
    results, failures = [], []

    def put():
        try:
            results.append(reg.put_rule_version(make_rule(), "case-1", "agent"))
        except Exception as e:  # noqa: BLE001 - the test reports whatever escaped
            failures.append(e)

    threads = [threading.Thread(target=put) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not failures and len(set(map(lambda r: r.rule_hash, results))) == 1
    assert db.execute("SELECT count(*) FROM rule_version").fetchone()[0] == 1


def test_concurrent_circulars_with_the_same_clauses_never_share_a_clause(reg, db):
    first = make_circular()
    second = first.model_copy(update={"id": "CIR-OTHER", "clauses": [
        c.model_copy(update={"circular_id": "CIR-OTHER"}) for c in first.clauses]})
    outcomes = []

    def put(c):
        try:
            reg.put_circular(c)
            outcomes.append("ok")
        except errors.Conflict:
            outcomes.append("conflict")

    threads = [threading.Thread(target=put, args=(c,)) for c in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["conflict", "ok"]  # a clause id is owned by the first circular
    assert db.execute("SELECT count(DISTINCT circular_id) FROM clause").fetchone()[0] == 1


def test_labels_survive_a_new_registry_object_and_cascade(reg, pg_url, schema):
    ref = seed(reg)
    reg.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
    other = PostgresRegistry(pg_url, schema=schema)  # a second process would see the same database
    try:
        assert other.label_of(f"rule:{ref.rule_id}@{ref.version}") == Label.RESTRICTED
    finally:
        other.close()


def test_a_label_cycle_does_not_loop_forever(reg, db):
    seed(reg)
    db.execute("INSERT INTO artifact_label (artifact_id, label) VALUES ('x:a', 'PUBLIC'), ('x:b', 'INTERNAL')")
    db.execute("INSERT INTO artifact_parent (child_id, parent_id) VALUES ('x:a', 'x:b'), ('x:b', 'x:a')")
    assert reg.label_of("x:a") == Label.INTERNAL


def test_an_unknown_schema_name_is_refused(pg_url):
    with pytest.raises(ValueError):
        PostgresRegistry(pg_url, schema='x"; DROP SCHEMA public; --')
