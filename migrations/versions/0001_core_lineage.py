"""core lineage tables: case, circular, clause, obligation, policy, mapping, rule, rule version"""
from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    # pgvector is not a trusted extension: provisioning creates it (setup script, compose init, DBA). Only check.
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
                RAISE EXCEPTION 'extension vector is missing: create it as superuser before migrating';
            END IF;
        END $$""")
    op.execute("CREATE DOMAIN sha256_hash AS text CHECK (VALUE ~ '^sha256:[0-9a-f]{64}$')")
    op.execute("CREATE DOMAIN label_name AS text CHECK (VALUE IN ('PUBLIC', 'INTERNAL', 'RESTRICTED'))")

    # business_unit is nullable for now; row-level security policies arrive with Keycloak (P7.2).
    op.execute("""
        CREATE TABLE case_record (
            case_id text PRIMARY KEY CHECK (length(case_id) > 0),
            requested_by text NOT NULL CHECK (length(requested_by) > 0),
            author text NOT NULL CHECK (length(author) > 0),
            business_unit text,
            created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""
        CREATE TABLE circular (
            circular_id text PRIMARY KEY CHECK (length(circular_id) > 0 AND circular_id NOT LIKE 'circular:%'),
            source_url text,
            content_hash sha256_hash NOT NULL,
            title text NOT NULL,
            issued date,
            effective_from date,
            supersedes text[] NOT NULL DEFAULT '{}',
            business_unit text,
            created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""
        CREATE TABLE clause (
            clause_id text PRIMARY KEY CHECK (length(clause_id) > 0 AND clause_id NOT LIKE 'clause:%'),
            circular_id text NOT NULL REFERENCES circular (circular_id),
            path text[] NOT NULL,
            text text NOT NULL,
            page int CHECK (page IS NULL OR page >= 1),
            refers_to text[] NOT NULL DEFAULT '{}')""")
    op.execute("CREATE INDEX clause_circular_idx ON clause (circular_id)")
    op.execute("""
        CREATE TABLE obligation (
            obligation_id text PRIMARY KEY CHECK (obligation_id ~ '^OBL-[A-Z0-9-]+$'),
            clause_id text NOT NULL REFERENCES clause (clause_id),
            modality text NOT NULL CHECK (modality IN ('MUST', 'MUST_NOT', 'SHOULD', 'MAY')),
            actor text NOT NULL,
            action text NOT NULL,
            condition jsonb NOT NULL DEFAULT '{}',
            threshold jsonb,
            deadline_days int CHECK (deadline_days IS NULL OR deadline_days >= 0),
            effective_from date,
            span_text text NOT NULL CHECK (length(span_text) > 0),
            span_hash sha256_hash NOT NULL,
            automatable text NOT NULL DEFAULT 'unknown' CHECK (automatable IN ('yes', 'partial', 'no', 'unknown')),
            extraction jsonb NOT NULL DEFAULT '{}')""")
    op.execute("CREATE INDEX obligation_clause_idx ON obligation (clause_id)")

    # Embedding dimension is left open: the embedding model and the index type are decided in P4.4.
    op.execute("""
        CREATE TABLE policy_doc (
            policy_hash sha256_hash PRIMARY KEY,
            title text NOT NULL,
            business_unit text,
            created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""
        CREATE TABLE policy_chunk (
            chunk_id text PRIMARY KEY,
            policy_hash sha256_hash NOT NULL REFERENCES policy_doc (policy_hash),
            policy_clause_id text NOT NULL,
            text text NOT NULL,
            embedding vector,
            fts tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED)""")
    op.execute("CREATE INDEX policy_chunk_fts_idx ON policy_chunk USING gin (fts)")

    op.execute("""
        CREATE TABLE rule (
            rule_id text PRIMARY KEY CHECK (rule_id ~ '^[A-Za-z0-9][A-Za-z0-9._-]*$'),
            case_id text NOT NULL REFERENCES case_record (case_id),
            UNIQUE (rule_id, case_id))""")
    op.execute("""
        CREATE TABLE rule_version (
            rule_id text NOT NULL,
            version int NOT NULL CHECK (version >= 1),
            rule_hash sha256_hash NOT NULL UNIQUE,
            body jsonb NOT NULL,
            case_id text NOT NULL,
            author text NOT NULL CHECK (length(author) > 0),
            effective_date date,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (rule_id, version),
            FOREIGN KEY (rule_id, case_id) REFERENCES rule (rule_id, case_id),
            UNIQUE (rule_id, version, rule_hash, case_id))""")

    # rule_ids and policy_clause_ids are arrays: a mapping can name rules that do not exist yet.
    op.execute("""
        CREATE TABLE mapping (
            mapping_id text PRIMARY KEY CHECK (mapping_id ~ '^mapping:[0-9a-f-]{36}$'),
            case_id text NOT NULL REFERENCES case_record (case_id),
            obligation_id text NOT NULL REFERENCES obligation (obligation_id),
            verdict text NOT NULL CHECK (verdict IN ('COVERED', 'PARTIAL', 'GAP', 'CONFLICT', 'NON_AUTOMATABLE')),
            policy_clause_ids text[] NOT NULL DEFAULT '{}',
            policy_hashes sha256_hash[] NOT NULL DEFAULT '{}',
            rule_ids text[] NOT NULL DEFAULT '{}',
            explanation text NOT NULL DEFAULT '',
            required_fields text[] NOT NULL DEFAULT '{}',
            backtestable boolean NOT NULL)""")
