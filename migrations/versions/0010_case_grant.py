"""case_grant: the approval REFERENCES (`token:<uuid>`, never a signed token) the API holds per case

The API used to keep them in memory, so an API restart between the approvals and the rollout start lost them.
Append-only; the newest row per (case, kind) wins.
"""
from alembic import op

revision = "0010"
down_revision = "0009"

ROLE = "regengine_runtime"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE case_grant (
            id         bigserial PRIMARY KEY,
            case_id    text NOT NULL CHECK (length(case_id) BETWEEN 1 AND 200),
            kind       text NOT NULL CHECK (kind IN ('publish', 'canary', 'live')),
            body       jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("CREATE INDEX case_grant_lookup ON case_grant (case_id, kind, id DESC)")
    op.execute("""CREATE TRIGGER case_grant_append_only BEFORE UPDATE OR DELETE ON case_grant
                  FOR EACH ROW EXECUTE FUNCTION forbid_change()""")
    op.execute("""CREATE TRIGGER case_grant_no_truncate BEFORE TRUNCATE ON case_grant
                  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                EXECUTE format('GRANT SELECT, INSERT ON %I.case_grant TO {ROLE}', current_schema());
                EXECUTE format('GRANT USAGE ON SEQUENCE %I.case_grant_id_seq TO {ROLE}', current_schema());
            END IF;
        END $$""")
