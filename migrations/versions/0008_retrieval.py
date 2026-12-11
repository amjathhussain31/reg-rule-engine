"""retrieval (P4.4): typed embeddings, HNSW and full-text indexes over policy chunks and rule versions

Embedding: 256-dimensional, produced locally by `services.retrieval.embed.HashingEmbedder` (no model download, no data
leaves the process). `rule_doc` holds one searchable text per rule version; like `policy_chunk` it is append-only.
"""
from alembic import op

revision = "0008"
down_revision = "0007"

ROLE = "regengine_runtime"
DIM = 256


def upgrade() -> None:
    op.execute(f"ALTER TABLE policy_chunk ALTER COLUMN embedding TYPE vector({DIM})")
    op.execute("CREATE INDEX policy_chunk_embedding_idx ON policy_chunk USING hnsw (embedding vector_cosine_ops)")
    op.execute(f"""
        CREATE TABLE rule_doc (
            rule_hash sha256_hash PRIMARY KEY REFERENCES rule_version (rule_hash),
            rule_id text NOT NULL,
            text text NOT NULL CHECK (length(text) BETWEEN 1 AND 20000),
            embedding vector({DIM}) NOT NULL,
            fts tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED)""")
    op.execute("CREATE INDEX rule_doc_fts_idx ON rule_doc USING gin (fts)")
    op.execute("CREATE INDEX rule_doc_embedding_idx ON rule_doc USING hnsw (embedding vector_cosine_ops)")
    op.execute("""CREATE TRIGGER rule_doc_append_only BEFORE UPDATE OR DELETE ON rule_doc
                  FOR EACH ROW EXECUTE FUNCTION forbid_change()""")
    op.execute("""CREATE TRIGGER rule_doc_no_truncate BEFORE TRUNCATE ON rule_doc
                  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                EXECUTE format('GRANT SELECT, INSERT ON %I.rule_doc TO {ROLE}', current_schema());
            END IF;
        END $$""")
