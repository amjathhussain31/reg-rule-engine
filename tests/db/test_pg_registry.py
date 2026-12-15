"""Behaviour that belongs to the PostgreSQL Registry itself (the shared ICD-1 suite runs in tests/contracts)."""
from __future__ import annotations

import logging
import threading
from decimal import Decimal

import pytest

from services.contracts import errors
from services.contracts.contract_tests.icd1 import (
    CIRCULAR_ID,
    make_circular,
    make_impact,
    make_obligation,
    make_rule,
)
from services.contracts.models import CaseInfo
from services.registry.labels import Label
from services.registry.models import Clause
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


SECRET = "SUPERSECRETPW"


def test_a_bad_database_url_is_refused_without_echoing_the_password(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValueError) as e:
        PostgresRegistry(f"password={SECRET} nonsense")
    assert SECRET not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__ is not False
    assert SECRET not in caplog.text


def test_an_unreachable_database_closes_the_pool_and_never_logs_the_password(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(RuntimeError) as e:
        PostgresRegistry(f"postgresql://regengine:{SECRET}@127.0.0.1:1/regengine", max_size=1)
    assert SECRET not in str(e.value) and SECRET not in caplog.text


def test_a_nul_byte_is_a_schema_failure_that_does_not_echo_the_input(reg):
    from services.registry.models import Clause

    c = make_circular()
    bad = Clause(id=f"{CIRCULAR_ID}/9", circular_id=CIRCULAR_ID, path=["9"], text="secret\x00text")
    with pytest.raises(errors.SchemaFailure) as e:
        reg.put_circular(c.model_copy(update={"clauses": [*c.clauses, bad]}))
    assert "secret" not in str(e.value)


def test_a_statement_that_runs_too_long_is_a_busy_conflict(db, pg_url, schema):
    r = PostgresRegistry(pg_url, schema=schema, statement_timeout_ms=200)
    try:
        with pytest.raises(errors.Conflict, match="busy"):
            r._run(lambda cur: cur.execute("SELECT pg_sleep(5)"))
    finally:
        r.close()


def test_an_impact_report_changed_behind_the_registrys_back_is_refused(reg, db):
    from services.contracts.contract_tests.icd1 import make_impact

    ref = seed(reg)
    impact = make_impact(ref.rule_hash)
    reg.put_impact_report(impact, "case-1")
    assert reg.get_impact_report(impact.id) == impact
    db.execute("ALTER TABLE impact_report DISABLE TRIGGER USER")
    db.execute("UPDATE impact_report SET report = jsonb_set(report, '{fires}', '0')")
    db.execute("ALTER TABLE impact_report ENABLE TRIGGER USER")
    with pytest.raises(errors.Conflict, match="was changed"):
        reg.get_impact_report(impact.id)


def test_an_obligation_whose_span_was_changed_is_no_longer_served_as_grounded(reg, db):
    seed(reg)
    db.execute("ALTER TABLE obligation DISABLE TRIGGER USER")
    db.execute("UPDATE obligation SET span_text = 'a different sentence entirely'")
    db.execute("ALTER TABLE obligation ENABLE TRIGGER USER")
    with pytest.raises(errors.Conflict, match="no longer grounded"):
        reg.get_obligations(["OBL-0142"])


def test_too_many_ids_in_one_call_are_refused(reg):
    with pytest.raises(errors.SchemaFailure):
        reg.get_obligations([f"OBL-{i}" for i in range(501)])


def test_a_concurrent_obligation_with_other_content_is_a_conflict_not_a_silent_success(reg, monkeypatch):
    seed(reg)  # OBL-0142 is stored with modality MUST
    real = reg._read_obligation
    calls = []

    def stale_view(cur, key):  # the first look happens "before" the other transaction committed
        calls.append(key)
        return None if len(calls) == 1 else real(cur, key)

    monkeypatch.setattr(reg, "_read_obligation", stale_view)
    with pytest.raises(errors.Conflict):
        reg.put_obligations("case-1", [make_obligation(modality="MAY")])


def test_a_rule_changed_after_approval_cannot_be_recorded_as_deployed(reg, db):
    from datetime import UTC, datetime

    from services.contracts.models import Decision, Receipt

    ref = seed(reg)
    aid = reg.record_approval("case-1", ref, Decision(approver="checker", decision="approve", rule_hash=ref.rule_hash))
    db.execute("ALTER TABLE rule_version DISABLE TRIGGER USER")
    db.execute("UPDATE rule_version SET body = jsonb_set(body, '{aggregate,value}', '\"1.00\"')")
    db.execute("ALTER TABLE rule_version ENABLE TRIGGER USER")
    receipt = Receipt(engine="sandbox", artifact_id="a1", rule_hash=ref.rule_hash,
                      published_at=datetime(2027, 3, 1, tzinfo=UTC), status="PUBLISHED")
    with pytest.raises(errors.Conflict, match="was changed"):
        reg.record_deployment("case-1", receipt, aid)


def test_an_impact_report_is_not_stored_for_rule_content_that_no_longer_matches_its_hash(reg, db):
    ref = seed(reg)
    db.execute("ALTER TABLE rule_version DISABLE TRIGGER USER")
    db.execute("UPDATE rule_version SET body = jsonb_set(body, '{aggregate,value}', '\"1.00\"')")
    db.execute("ALTER TABLE rule_version ENABLE TRIGGER USER")
    with pytest.raises(errors.Conflict, match="was changed"):
        reg.put_impact_report(make_impact(ref.rule_hash), "case-1")


@pytest.mark.parametrize("field,value", [("page", 2**40)])
def test_numbers_the_database_cannot_hold_are_schema_failures(reg, field, value):
    from services.registry.models import Clause

    c = make_circular()
    bad = Clause(id=f"{CIRCULAR_ID}/9", circular_id=CIRCULAR_ID, path=["9"], text="x", **{field: value})
    with pytest.raises(errors.SchemaFailure):
        reg.put_circular(c.model_copy(update={"clauses": [*c.clauses, bad]}))


def test_reputting_the_same_circular_is_idempotent_whatever_the_database_collation(reg):
    """Found by the first real run: clause ids that sort differently under en_US and under codepoint order made an
    identical re-submission a false Conflict. The read order must be Python's sorted() order."""
    ids = [f"{CIRCULAR_ID}/{n}" for n in ("preamble", "Z", "8(a)", "10", "1", "a-b", "A_b")]
    cl = [Clause(id=i, circular_id=CIRCULAR_ID, path=[i.rsplit("/", 1)[1]], text="t " + i) for i in ids]
    circ = make_circular().model_copy(update={"clauses": cl})
    reg.put_circular(circ)
    reg.put_circular(circ.model_copy(update={"clauses": list(reversed(cl))}))   # no Conflict
    assert [c.id for c in reg.get_circular(CIRCULAR_ID).clauses] == sorted(ids)
