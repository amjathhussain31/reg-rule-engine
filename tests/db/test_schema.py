"""P1.2 acceptance: the section 12 schema, built by forward-only Alembic migrations written as raw SQL (ADR 0003)."""
from __future__ import annotations

import io
import re
import shutil

import pytest
from alembic import command

from tests.db.conftest import H1, H2, MIGRATIONS, alembic_config

VERSIONS = sorted((MIGRATIONS / "versions").glob("0*.py"))
EXPECTED_TABLES = {
    "alembic_version", "case_record", "circular", "clause", "obligation", "policy_doc", "policy_chunk", "mapping",
    "rule", "rule_version", "artifact_label", "artifact_parent", "audit_event", "impact_report", "approval_pack",
    "approval", "approval_event", "deployment", "model_call_audit", "gold_set_item", "snapshot_pin", "rule_doc",
    "approval_token", "token_nonce", "approver_record", "guardrail_ack", "engine_observation", "case_grant",
}
APPEND_ONLY = ["rule_version", "impact_report", "approval_pack", "approval", "approval_event", "deployment",
               "audit_event", "model_call_audit", "clause", "obligation", "mapping", "rule", "policy_doc",
               "policy_chunk", "artifact_parent", "snapshot_pin", "rule_doc", "approval_token", "token_nonce",
               "approver_record", "guardrail_ack", "engine_observation", "case_grant"]


# ---- static rules (need no database) --------------------------------------------------------------------------

def test_migrations_exist_and_are_forward_only():
    assert len(VERSIONS) >= 3
    for p in VERSIONS:
        text = p.read_text()
        assert "def upgrade()" in text, p.name
        assert "def downgrade" not in text, f"{p.name}: migrations are forward-only (section 12, 19)"


def test_migrations_never_create_the_extension():
    # pgvector is not a trusted extension: the application role cannot create it (spike, ADR 0003).
    for p in VERSIONS:
        assert not re.search(r"CREATE\s+EXTENSION", p.read_text(), re.I), p.name


def test_env_runs_one_transaction_per_migration():
    assert "transaction_per_migration=True" in (MIGRATIONS / "env.py").read_text()


def test_offline_sql_can_be_generated(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/x")
    monkeypatch.delenv("REGENGINE_SCHEMA", raising=False)
    buf = io.StringIO()
    cfg = alembic_config()
    cfg.output_buffer = buf
    command.upgrade(cfg, "head", sql=True)
    sql = buf.getvalue()
    assert "CREATE TABLE rule_version" in sql and sql.count("BEGIN;") >= 3 and "CREATE EXTENSION" not in sql


# ---- database tests -------------------------------------------------------------------------------------------

def tables(db) -> set[str]:
    rows = db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")
    return {r[0] for r in rows.fetchall()}


def test_upgrade_from_empty_creates_all_tables(db):
    assert tables(db) == EXPECTED_TABLES
    head = db.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert head == VERSIONS[-1].stem.split("_")[0]


def test_upgrade_is_idempotent(db):
    command.upgrade(alembic_config(), "head")  # second run: nothing to do, no error
    assert tables(db) == EXPECTED_TABLES


def test_failing_migration_leaves_schema_unchanged(schema, pg_url, tmp_path):
    import psycopg

    script = tmp_path / "mig"
    (script / "versions").mkdir(parents=True)
    shutil.copy(MIGRATIONS / "env.py", script / "env.py")
    (script / "script.py.mako").write_text("")
    (script / "versions" / "0001_ok.py").write_text(
        'revision = "0001"\ndown_revision = None\nfrom alembic import op\n\n\n'
        'def upgrade():\n    op.execute("CREATE TABLE ok_table (id int)")\n')
    (script / "versions" / "0002_broken.py").write_text(
        'revision = "0002"\ndown_revision = "0001"\nfrom alembic import op\n\n\n'
        'def upgrade():\n    op.execute("CREATE TABLE half_done (id int)")\n    op.execute("SELECT 1/0")\n')
    with pytest.raises(Exception, match="division by zero"):
        command.upgrade(alembic_config(script), "head")
    with psycopg.connect(pg_url, autocommit=True, options=f"-csearch_path={schema},public") as c:
        assert c.execute("SELECT to_regclass('half_done')").fetchone()[0] is None
        assert c.execute("SELECT to_regclass('ok_table')").fetchone()[0] is not None
        assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0001"


def seed_case(db, case="case-1", author="alice"):
    db.execute("INSERT INTO case_record (case_id, requested_by, author) VALUES (%s, 'rita', %s)", (case, author))


def seed_chain(db, case="case-1"):
    seed_case(db, case)
    db.execute("INSERT INTO circular (circular_id, content_hash, title) VALUES ('CIR-1', %s, 't')", (H1,))
    db.execute("INSERT INTO clause (clause_id, circular_id, path, text) VALUES ('CIR-1/4.2', 'CIR-1', '{4,4.2}', 'x')")
    db.execute("INSERT INTO obligation (obligation_id, clause_id, modality, actor, action, span_text, span_hash) "
               "VALUES ('OBL-1', 'CIR-1/4.2', 'MUST', 'bank', 'report', 'x', %s)", (H1,))


def seed_rule(db, case="case-1", rule="r1", version=1, h=H1):
    db.execute("INSERT INTO rule (rule_id, case_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (rule, case))
    db.execute("INSERT INTO rule_version (rule_id, version, rule_hash, body, case_id, author) "
               "VALUES (%s, %s, %s, '{}', %s, 'alice')", (rule, version, h, case))


def seed_approval(db, aid="approval:11111111-1111-4111-8111-111111111111", decision="approve", h=H1, case="case-1"):
    db.execute("INSERT INTO approval (approval_id, case_id, rule_id, version, rule_hash, approver, decision) "
               "VALUES (%s, %s, 'r1', 1, %s, 'bob', %s)", (aid, case, h, decision))
    return aid


DEP = "deployment:22222222-2222-4222-8222-222222222222"


def seed_deployment(db, approval_id, h=H1, case="case-1", dep=DEP):
    db.execute("INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, %s, 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
               (dep, case, h, approval_id))


def raises(db, sql, params=(), kind=None):
    import psycopg

    with pytest.raises(kind or psycopg.Error) as e:
        db.execute(sql, params)
    return str(e.value)


def test_hash_columns_reject_malformed_hashes(db):
    import psycopg

    seed_case(db)
    for bad in ("sha256:abc", "SHA256:" + "a" * 64, "sha256:" + "A" * 64, "md5:" + "a" * 32):
        raises(db, "INSERT INTO circular (circular_id, content_hash, title) VALUES ('C', %s, 't')", (bad,),
               psycopg.errors.CheckViolation)


def test_raw_clause_ids_must_not_carry_the_artefact_prefix(db):
    import psycopg

    seed_chain(db)
    raises(db, "INSERT INTO clause (clause_id, circular_id, path, text) VALUES ('clause:CIR-1/9', 'CIR-1', '{9}', 'x')",
           kind=psycopg.errors.CheckViolation)


def test_duplicate_clause_ids_are_rejected(db):
    import psycopg

    seed_chain(db)
    raises(db, "INSERT INTO clause (clause_id, circular_id, path, text) VALUES ('CIR-1/4.2', 'CIR-1', '{4}', 'y')",
           kind=psycopg.errors.UniqueViolation)


def test_lineage_foreign_keys(db):
    import psycopg

    seed_case(db)
    raises(db, "INSERT INTO clause (clause_id, circular_id, path, text) VALUES ('X/1', 'X', '{1}', 'x')",
           kind=psycopg.errors.ForeignKeyViolation)
    seed_chain(db, "case-2")
    raises(db, "INSERT INTO obligation (obligation_id, clause_id, modality, actor, action, span_text, span_hash) "
               "VALUES ('OBL-2', 'NOPE/1', 'MUST', 'a', 'b', 'x', %s)", (H1,), psycopg.errors.ForeignKeyViolation)


def test_obligation_modality_and_id_format_are_checked(db):
    import psycopg

    seed_chain(db)
    base = ("INSERT INTO obligation (obligation_id, clause_id, modality, actor, action, span_text, span_hash) "
            "VALUES (%s, 'CIR-1/4.2', %s, 'a', 'b', 'x', %s)")
    raises(db, base, ("OBL-2", "WISH", H1), psycopg.errors.CheckViolation)
    raises(db, base, ("obl-2", "MUST", H1), psycopg.errors.CheckViolation)


def _v(*head: float) -> str:
    """A 256-dimensional vector literal (migration 0008 types the column) starting with `head`."""
    return "[" + ",".join(str(x) for x in (*head, *([0] * (256 - len(head))))) + "]"


def test_pgvector_column_and_full_text_work(db):
    db.execute("INSERT INTO policy_doc (policy_hash, title) VALUES (%s, 'AML policy')", (H1,))
    db.execute("INSERT INTO policy_chunk (chunk_id, policy_hash, policy_clause_id, text, embedding) "
               "VALUES ('c1', %s, 'AML/3.1', 'transactions above the threshold are reported', %s)", (H1, _v(1, 0, 0)))
    db.execute("INSERT INTO policy_chunk (chunk_id, policy_hash, policy_clause_id, text, embedding) "
               "VALUES ('c2', %s, 'AML/3.2', 'unrelated retention text', %s)", (H1, _v(0, 1, 0)))
    near = db.execute("SELECT chunk_id FROM policy_chunk ORDER BY embedding <-> %s::vector LIMIT 1",
                      (_v(0.9, 0.1, 0),)).fetchone()
    assert near[0] == "c1"
    hit = db.execute("SELECT chunk_id FROM policy_chunk WHERE fts @@ plainto_tsquery('english', 'reported')").fetchall()
    assert [r[0] for r in hit] == ["c1"]


def test_only_business_unit_may_change_on_circular_and_case_record(db):
    import psycopg

    seed_chain(db)
    db.execute("UPDATE circular SET business_unit = 'retail'")
    raises(db, "UPDATE circular SET title = 'other'", kind=psycopg.errors.RaiseException)
    raises(db, "UPDATE circular SET content_hash = %s", (H2,), psycopg.errors.RaiseException)
    raises(db, "UPDATE case_record SET author = 'mallory'", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM circular", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM case_record", kind=psycopg.errors.RaiseException)
    raises(db, "TRUNCATE circular CASCADE", kind=psycopg.errors.RaiseException)


def seed_everything(db):
    seed_chain(db)
    seed_rule(db)
    db.execute("INSERT INTO mapping (mapping_id, case_id, obligation_id, verdict, backtestable) VALUES "
               "('mapping:88888888-8888-4888-8888-888888888888', 'case-1', 'OBL-1', 'GAP', true)")
    db.execute("INSERT INTO policy_doc (policy_hash, title) VALUES (%s, 'p')", (H1,))
    db.execute("INSERT INTO policy_chunk (chunk_id, policy_hash, policy_clause_id, text) VALUES ('c1', %s, 'P/1', 't')",
               (H1,))
    db.execute("INSERT INTO artifact_parent (child_id, parent_id) VALUES ('clause:CIR-1/4.2', 'circular:CIR-1')")
    db.execute("INSERT INTO approval_pack (pack_id, case_id, rule_id, version, rule_hash, body) VALUES "
               "('pack:99999999-9999-4999-8999-999999999999', 'case-1', 'r1', 1, %s, '{}')", (H1,))
    db.execute("INSERT INTO model_call_audit (model_used, data_class) VALUES ('m', 'PUBLIC')")


CHANGES = {
    "clause": "UPDATE clause SET text = 'tampered'",
    "obligation": "UPDATE obligation SET span_text = 'tampered'",
    "mapping": "UPDATE mapping SET verdict = 'COVERED'",
    "rule": "UPDATE rule SET case_id = 'case-1'",
    "policy_doc": "UPDATE policy_doc SET title = 'tampered'",
    "policy_chunk": "UPDATE policy_chunk SET text = 'tampered'",
    "artifact_parent": "UPDATE artifact_parent SET parent_id = 'circular:OTHER'",
    "approval_pack": "UPDATE approval_pack SET body = '{\"x\": 1}'",
    "model_call_audit": "UPDATE model_call_audit SET model_used = 'x'",
}


@pytest.mark.parametrize("table", sorted(CHANGES))
def test_lineage_and_audit_tables_reject_update_delete_and_truncate(db, table):
    import psycopg

    seed_everything(db)
    raises(db, CHANGES[table], kind=psycopg.errors.RaiseException)
    raises(db, f"DELETE FROM {table}", kind=psycopg.errors.RaiseException)
    raises(db, f"TRUNCATE {table} CASCADE", kind=psycopg.errors.RaiseException)


def test_business_unit_column_is_nullable(db):
    seed_case(db)
    assert db.execute("SELECT business_unit FROM case_record").fetchone()[0] is None
    db.execute("UPDATE case_record SET business_unit = 'retail'")  # the one column that may change later (RLS, P7.2)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_triggers_exist(db, table):
    rows = db.execute("SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
                      (table,)).fetchall()
    assert rows, f"{table} has no immutability trigger"


def test_snapshot_pins_are_append_only_and_real_data_must_be_restricted(db):
    import psycopg

    h = "sha256:" + "a" * 64
    db.execute("INSERT INTO snapshot_pin (snapshot_id, snapshot_hash, label, synthetic) "
               "VALUES ('snapshot:p', %s, 'RESTRICTED', false)", (h,))
    raises(db, "UPDATE snapshot_pin SET label = 'PUBLIC'", kind=psycopg.errors.RaiseException)
    raises(db, "UPDATE snapshot_pin SET synthetic = true", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM snapshot_pin", kind=psycopg.errors.RaiseException)
    raises(db, "TRUNCATE snapshot_pin", kind=psycopg.errors.RaiseException)
    raises(db, f"INSERT INTO snapshot_pin (snapshot_id, snapshot_hash, label, synthetic) "
               f"VALUES ('snapshot:q', '{h}', 'PUBLIC', false)", kind=psycopg.errors.CheckViolation)
    db.execute("INSERT INTO snapshot_pin (snapshot_id, snapshot_hash, label, synthetic) "
               f"VALUES ('snapshot:r', '{h}', 'PUBLIC', true)")  # synthetic data may carry any label


def test_rule_versions_are_immutable(db):
    import psycopg

    seed_chain(db)
    seed_rule(db)
    raises(db, "UPDATE rule_version SET body = '{\"x\":1}'", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM rule_version", kind=psycopg.errors.RaiseException)
    raises(db, "TRUNCATE rule_version")  # blocked: by the foreign keys that reference it
    raises(db, "TRUNCATE rule_version CASCADE", kind=psycopg.errors.RaiseException)  # blocked: by our trigger
    # the same rule id and version cannot be written twice, and a hash identifies one version only
    raises(db, "INSERT INTO rule_version (rule_id, version, rule_hash, body, case_id, author) "
               "VALUES ('r1', 1, %s, '{}', 'case-1', 'alice')", (H2,), psycopg.errors.UniqueViolation)
    raises(db, "INSERT INTO rule_version (rule_id, version, rule_hash, body, case_id, author) "
               "VALUES ('r1', 2, %s, '{}', 'case-1', 'alice')", (H1,), psycopg.errors.UniqueViolation)


def test_audit_events_are_append_only(db):
    import psycopg

    db.execute("INSERT INTO audit_event (ts, actor, actor_role, action, object_ref, event_hash) "
               "VALUES (now(), 'a', 'r', 'case.received', 'circular:CIR-1', %s)", (H1,))  # chain needs a hash (0005)
    raises(db, "UPDATE audit_event SET actor = 'x'", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM audit_event", kind=psycopg.errors.RaiseException)
    raises(db, "TRUNCATE audit_event", kind=psycopg.errors.RaiseException)


def test_approval_is_bound_to_the_rule_hash_and_case(db):
    import psycopg

    seed_chain(db)
    seed_case(db, "case-2")
    seed_rule(db)
    seed_approval(db)  # correct hash and case
    raises(db, "INSERT INTO approval (approval_id, case_id, rule_id, version, rule_hash, approver, decision) "
               "VALUES ('approval:33333333-3333-4333-8333-333333333333', 'case-1', 'r1', 1, %s, 'bob', 'approve')",
           (H2,), psycopg.errors.ForeignKeyViolation)  # wrong hash (invariant 4)
    raises(db, "INSERT INTO approval (approval_id, case_id, rule_id, version, rule_hash, approver, decision) "
               "VALUES ('approval:44444444-4444-4444-8444-444444444444', 'case-2', 'r1', 1, %s, 'bob', 'approve')",
           (H1,), psycopg.errors.ForeignKeyViolation)  # another case's approval of this rule
    raises(db, "UPDATE approval SET decision = 'reject'", kind=psycopg.errors.RaiseException)


def test_deployment_needs_an_approve_for_the_same_hash_and_case(db):
    import psycopg

    seed_chain(db)
    seed_case(db, "case-2")
    seed_rule(db)
    rej = seed_approval(db, decision="reject")
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H1, rej), psycopg.errors.RaiseException)  # a reject is not an approval
    seed_approval(db, "approval:55555555-5555-4555-8555-555555555555", "changes")
    good = seed_approval(db, "approval:66666666-6666-4666-8666-666666666666")
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, 'approval:nope', 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H1))  # no such approval: rejected (by the trigger or the key, whichever Postgres checks first)
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-2', 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H1, good), psycopg.errors.ForeignKeyViolation)  # approval from a different case
    seed_deployment(db, good)
    raises(db, "DELETE FROM deployment", kind=psycopg.errors.RaiseException)  # rollback is a pointer flip, not a delete


def test_deployment_cannot_rest_on_an_approval_of_another_version(db):
    import psycopg

    seed_chain(db)
    seed_rule(db)
    seed_rule(db, version=2, h=H2)
    v1_approval = seed_approval(db)  # approves r1@1 (H1)
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 2, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H2, v1_approval), psycopg.errors.ForeignKeyViolation)  # invariant 4: bound to the rule hash


def test_a_temp_table_cannot_shadow_what_the_triggers_read(db):
    """Reproduced by the P1.2 review: without a pinned search_path a pg_temp 'approval' table fooled the trigger."""
    import psycopg

    seed_chain(db)
    seed_rule(db)
    rej = seed_approval(db, decision="reject")
    db.execute("CREATE TEMP TABLE approval (approval_id text, decision text)")
    db.execute("INSERT INTO pg_temp.approval VALUES (%s, 'approve')", (rej,))
    db.execute("CREATE TEMP TABLE approval_event (seq bigint, approval_id text)")  # a forged, very late event
    db.execute("INSERT INTO pg_temp.approval_event VALUES (999999, %s)", (rej,))
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H1, rej), psycopg.errors.RaiseException)


def test_functions_pin_their_search_path(db):
    rows = db.execute("SELECT proname, proconfig FROM pg_proc WHERE pronamespace = current_schema()::regnamespace "
                      "AND proname IN ('forbid_change', 'label_rank', 'label_only_up', 'deployment_needs_approve', "
                      "'approval_first_event', 'only_business_unit_may_change', 'approval_event_stamp')").fetchall()
    assert len(rows) == 7
    for name, config in rows:
        assert config and config[0].startswith("search_path=pg_catalog,") and config[0].endswith("pg_temp"), name


def test_a_later_reject_voids_an_earlier_approve_until_it_is_recorded_again(db):
    import psycopg

    seed_chain(db)
    seed_rule(db)
    a1 = seed_approval(db)
    seed_approval(db, "approval:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", decision="reject")
    ins = ("INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
           "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')")
    raises(db, ins, (DEP, H1, a1), psycopg.errors.RaiseException)  # a later reject overrides the approve
    db.execute("INSERT INTO approval_event (approval_id) VALUES (%s)", (a1,))  # the same approve, recorded again
    db.execute(ins, (DEP, H1, a1))
    raises(db, "UPDATE approval_event SET approval_id = %s", (a1,), psycopg.errors.RaiseException)


def test_event_order_cannot_be_forged_by_the_caller(db):
    """Review 2, M1: an explicit seq used to let one insert disable every later reject."""
    import psycopg

    seed_chain(db)
    seed_rule(db)
    a1 = seed_approval(db)
    seed_approval(db, "approval:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", decision="reject")
    db.execute("INSERT INTO approval_event (seq, approval_id, recorded_at) VALUES (1000000, %s, '2000-01-01')", (a1,))
    seed_approval(db, "approval:bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", decision="reject")  # a later reject
    seqs = [r[0] for r in db.execute("SELECT seq FROM approval_event ORDER BY seq").fetchall()]
    assert max(seqs) < 1000, "the caller's seq must be replaced by the sequence"
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, %s, 'sandbox', 'a1', 'PUBLISHED')",
           (DEP, H1, a1), psycopg.errors.RaiseException)


def test_a_concurrent_reject_blocks_a_deployment(schema, pg_url, db):
    """Review 2, S1: under READ COMMITTED a deployment must wait for an uncommitted reject on the same rule hash."""
    import threading
    import time

    import psycopg

    seed_chain(db)
    seed_rule(db)
    a1 = seed_approval(db)
    opts = f"-csearch_path={schema},public"
    outcome: dict = {}
    t1 = psycopg.connect(pg_url, options=opts)  # not autocommit: the reject stays uncommitted
    th = None
    try:
        t1.execute("INSERT INTO approval (approval_id, case_id, rule_id, version, rule_hash, approver, decision) "
                   "VALUES ('approval:cccccccc-cccc-4ccc-8ccc-cccccccccccc', 'case-1', 'r1', 1, %s, 'carol', 'reject')",
                   (H1,))

        def deploy():
            with psycopg.connect(pg_url, options=opts, autocommit=True) as t2:
                try:
                    seed_deployment(t2, a1)
                    outcome["result"] = "deployed"
                except psycopg.errors.RaiseException:
                    outcome["result"] = "refused"

        th = threading.Thread(target=deploy)
        th.start()
        time.sleep(1.0)
        assert th.is_alive(), "the deployment should be waiting for the uncommitted reject"
        t1.commit()
        th.join(10)
        assert outcome == {"result": "refused"}
    finally:  # never leave an open transaction behind: it would block the schema teardown
        t1.rollback()
        t1.close()
        if th is not None:
            th.join(10)


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_deployments_are_refused_outside_read_committed(db, pg_url, schema, level):
    """Review 3: the lock cannot refresh an older snapshot, so only READ COMMITTED may insert a deployment."""
    import psycopg

    seed_chain(db)
    seed_rule(db)
    a1 = seed_approval(db)
    with psycopg.connect(pg_url, options=f"-csearch_path={schema},public") as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        with pytest.raises(psycopg.errors.RaiseException, match="READ COMMITTED"):
            seed_deployment(conn, a1)
        conn.rollback()


def test_a_rule_version_must_belong_to_the_case_of_its_rule(db):
    import psycopg

    seed_chain(db)
    seed_case(db, "case-2")
    seed_rule(db)
    raises(db, "INSERT INTO rule_version (rule_id, version, rule_hash, body, case_id, author) "
               "VALUES ('r1', 2, %s, '{}', 'case-2', 'alice')", (H2,), psycopg.errors.ForeignKeyViolation)


def test_only_published_or_active_receipts_are_deployments(db):
    import psycopg

    seed_chain(db)
    seed_rule(db)
    a = seed_approval(db)
    raises(db, "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
               "artifact_id, status) VALUES (%s, 'case-1', 'r1', 1, %s, %s, 'sandbox', 'a1', 'FAILED')",
           (DEP, H1, a), psycopg.errors.CheckViolation)


def test_labels_cannot_be_moved_to_another_artefact(db):
    import psycopg

    db.execute("INSERT INTO artifact_label (artifact_id, label) VALUES ('circular:CIR-1', 'RESTRICTED')")
    raises(db, "UPDATE artifact_label SET artifact_id = 'circular:OTHER'", kind=psycopg.errors.RaiseException)
    raises(db, "TRUNCATE artifact_label", kind=psycopg.errors.RaiseException)


def test_labels_only_go_up(db):
    import psycopg

    db.execute("INSERT INTO artifact_label (artifact_id, label) VALUES ('circular:CIR-1', 'INTERNAL')")
    db.execute("UPDATE artifact_label SET label = 'RESTRICTED'")  # raising is allowed
    raises(db, "UPDATE artifact_label SET label = 'PUBLIC'", kind=psycopg.errors.RaiseException)
    raises(db, "UPDATE artifact_label SET label = 'INTERNAL'", kind=psycopg.errors.RaiseException)
    raises(db, "DELETE FROM artifact_label", kind=psycopg.errors.RaiseException)
    raises(db, "INSERT INTO artifact_label (artifact_id, label) VALUES ('circular:X', 'SECRET')",
           kind=psycopg.errors.CheckViolation)


def test_artifact_parent_rejects_self_reference_and_bad_ids(db):
    import psycopg

    raises(db, "INSERT INTO artifact_parent (child_id, parent_id) VALUES ('clause:A/1', 'clause:A/1')",
           kind=psycopg.errors.CheckViolation)
    raises(db, "INSERT INTO artifact_parent (child_id, parent_id) VALUES ('nonsense', 'circular:A')",
           kind=psycopg.errors.CheckViolation)
    db.execute("INSERT INTO artifact_parent (child_id, parent_id) VALUES ('clause:A/1', 'circular:A')")


def test_impact_report_checks_and_immutability(db):
    import psycopg

    seed_chain(db)
    seed_rule(db)
    ins = ("INSERT INTO impact_report (impact_id, case_id, rule_hash, snapshot_id, snapshot_hash, engine_version, "
           "records, fires, fire_rate, report, result_hash) VALUES (%s, 'case-1', %s, 'snap-1', %s, '1.0', %s, %s, "
           "%s, '{}', %s)")
    iid = "impact:77777777-7777-4777-8777-777777777777"
    raises(db, ins, (iid, H1, H2, 10, 11, "0.5", H1), psycopg.errors.CheckViolation)  # fires > records
    db.execute(ins, (iid, H1, H2, 10, 5, "0.5", H1))
    assert db.execute("SELECT fire_rate FROM impact_report").fetchone()[0].__class__.__name__ == "Decimal"
    raises(db, "UPDATE impact_report SET fires = 6", kind=psycopg.errors.RaiseException)


def test_schema_has_no_float_columns(db):
    rows = db.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = "
                      "current_schema() AND data_type IN ('real', 'double precision')").fetchall()
    assert rows == [], "money and rates are numeric, never float"
