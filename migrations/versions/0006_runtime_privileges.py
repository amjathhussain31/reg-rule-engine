"""least privilege: the runtime role may SELECT and INSERT (and raise labels), nothing else.

The append-only triggers stop ordinary UPDATE/DELETE/TRUNCATE, but the table OWNER can switch them off
(ALTER TABLE ... DISABLE TRIGGER) and a superuser can set session_replication_role. So the services must connect as a
role that owns nothing. The role itself is created by provisioning (like the `vector` extension, ADR 0003):
    CREATE ROLE regengine_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    CREATE ROLE <login-user> LOGIN PASSWORD '...' IN ROLE regengine_runtime;   -- what the services use
If the role does not exist when this migration runs, nothing is granted and a NOTICE is printed:
`tests/db/test_privileges.py` fails in CI when that happens, and docs/PROGRESS.md lists it as a deployment step.
Future migrations that add a table MUST grant it explicitly (a test fails if a table has no SELECT grant).
"""
from alembic import op

revision = "0006"
down_revision = "0005"

ROLE = "regengine_runtime"


def upgrade() -> None:
    op.execute(f"""
        DO $$
        DECLARE s text := current_schema();
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                RAISE NOTICE 'role {ROLE} does not exist: no runtime privileges granted';
                RETURN;
            END IF;
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM {ROLE}', s);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM {ROLE}', s);
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM {ROLE}', s);
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO {ROLE}', s);
            EXECUTE format('GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA %I TO {ROLE}', s);
            EXECUTE format('REVOKE ALL ON %I.alembic_version FROM {ROLE}', s);        
            EXECUTE format('GRANT UPDATE (label, updated_at) ON %I.artifact_label TO {ROLE}', s);
            EXECUTE format('GRANT UPDATE (business_unit) ON %I.circular TO {ROLE}', s);
            EXECUTE format('GRANT UPDATE (business_unit) ON %I.case_record TO {ROLE}', s);
            EXECUTE format('GRANT USAGE ON ALL SEQUENCES IN SCHEMA %I TO {ROLE}', s); 
        END $$""")
