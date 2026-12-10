"""labels, audit, and downstream artefacts: impact, pack, approval, deployment, model-call audit, gold set"""
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    # Labels follow a derived-from graph (P1.1): artifact_parent holds the edges, artifact_label the current label.
    op.execute("""
        CREATE TABLE artifact_label (
            artifact_id text PRIMARY KEY CHECK (artifact_id ~ '^[a-z]+:.+'),
            label label_name NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""
        CREATE TABLE artifact_parent (
            child_id text NOT NULL CHECK (child_id ~ '^[a-z]+:.+'),
            parent_id text NOT NULL CHECK (parent_id ~ '^[a-z]+:.+'),
            PRIMARY KEY (child_id, parent_id),
            CHECK (child_id <> parent_id))""")
    op.execute("CREATE INDEX artifact_parent_parent_idx ON artifact_parent (parent_id)")

    # Audit rows carry references only (27.2). prev_hash and event_hash are reserved for the P1.5 hash chain.
    op.execute("""
        CREATE TABLE audit_event (
            seq bigserial PRIMARY KEY,
            ts timestamptz NOT NULL,
            actor text NOT NULL CHECK (length(actor) > 0),
            actor_role text NOT NULL CHECK (length(actor_role) > 0),
            case_id text,
            action text NOT NULL,
            object_ref text NOT NULL CHECK (length(object_ref) > 0),
            before_hash sha256_hash,
            after_hash sha256_hash,
            detail jsonb NOT NULL DEFAULT '{}',
            prev_hash sha256_hash,
            event_hash sha256_hash)""")
    op.execute("CREATE INDEX audit_event_case_idx ON audit_event (case_id)")

    # Backtest result, pinned to (rule hash, snapshot hash, engine version): invariant 5. Money-like values are numeric.
    op.execute("""
        CREATE TABLE impact_report (
            impact_id text PRIMARY KEY CHECK (impact_id ~ '^impact:[0-9a-f-]{36}$'),
            case_id text NOT NULL REFERENCES case_record (case_id),
            rule_hash sha256_hash NOT NULL REFERENCES rule_version (rule_hash),
            snapshot_id text NOT NULL,
            snapshot_hash sha256_hash NOT NULL,
            engine_version text NOT NULL CHECK (length(engine_version) > 0),
            records bigint NOT NULL CHECK (records >= 0),
            fires bigint NOT NULL CHECK (fires >= 0),
            fire_rate numeric NOT NULL CHECK (fire_rate >= 0 AND fire_rate <= 1),
            report jsonb NOT NULL,
            result_hash sha256_hash NOT NULL,
            CHECK (fires <= records))""")
    op.execute("CREATE INDEX impact_report_pin_idx ON impact_report (rule_hash, snapshot_hash, engine_version)")

    op.execute("""
        CREATE TABLE approval_pack (
            pack_id text PRIMARY KEY CHECK (pack_id ~ '^pack:[0-9a-f-]{36}$'),
            case_id text NOT NULL REFERENCES case_record (case_id),
            rule_id text NOT NULL,
            version int NOT NULL,
            rule_hash sha256_hash NOT NULL,
            body jsonb NOT NULL,
            FOREIGN KEY (rule_id, version, rule_hash, case_id)
                REFERENCES rule_version (rule_id, version, rule_hash, case_id))""")

    # Invariant 4: an approval is bound to one exact rule version, hash and case (composite foreign key).
    op.execute("""
        CREATE TABLE approval (
            approval_id text PRIMARY KEY CHECK (approval_id ~ '^approval:[0-9a-f-]{36}$'),
            case_id text NOT NULL,
            rule_id text NOT NULL,
            version int NOT NULL,
            rule_hash sha256_hash NOT NULL,
            approver text NOT NULL CHECK (length(approver) > 0),
            decision text NOT NULL CHECK (decision IN ('approve', 'reject', 'changes')),
            comment text NOT NULL DEFAULT '',
            decided_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (rule_id, version, rule_hash, case_id)
                REFERENCES rule_version (rule_id, version, rule_hash, case_id),
            UNIQUE (approval_id, rule_hash, case_id))""")
    # approval_id is content-addressed, so re-recording the same decision reuses the row. Every recording (first or
    # repeat) adds an event; the highest seq per rule hash and case is the latest decision (ICD-1 ordering rule).
    op.execute("""
        CREATE TABLE approval_event (
            seq bigserial PRIMARY KEY,
            approval_id text NOT NULL REFERENCES approval (approval_id),
            recorded_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("CREATE INDEX approval_event_approval_idx ON approval_event (approval_id, seq)")

    # Deployments reference (rule id, version, hash) and an approval for that exact hash and case.
    op.execute("""
        CREATE TABLE deployment (
            deployment_id text PRIMARY KEY CHECK (deployment_id ~ '^deployment:[0-9a-f-]{36}$'),
            case_id text NOT NULL,
            rule_id text NOT NULL,
            version int NOT NULL,
            rule_hash sha256_hash NOT NULL,
            approval_id text NOT NULL,
            engine text NOT NULL CHECK (length(engine) > 0),
            artifact_id text NOT NULL,
            status text NOT NULL CHECK (status IN ('PUBLISHED', 'ACTIVE')),  -- other receipt states are no deployment
            deployed_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (rule_id, version, rule_hash, case_id)
                REFERENCES rule_version (rule_id, version, rule_hash, case_id),
            FOREIGN KEY (approval_id, rule_hash, case_id) REFERENCES approval (approval_id, rule_hash, case_id))""")

    # Minimal tables for later phases (P3 gateway audit, P5.1 gold set); columns can grow in later migrations.
    op.execute("""
        CREATE TABLE model_call_audit (
            call_id bigserial PRIMARY KEY,
            ts timestamptz NOT NULL DEFAULT now(),
            case_id text,
            model_used text NOT NULL,
            data_class label_name NOT NULL,
            detail jsonb NOT NULL DEFAULT '{}')""")
    op.execute("""
        CREATE TABLE gold_set_item (
            item_id text PRIMARY KEY,
            kind text NOT NULL,
            body jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now())""")
