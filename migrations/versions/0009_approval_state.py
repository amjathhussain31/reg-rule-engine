"""approval state and engine observations (full-app item 3, ADR 0005)

The approval service (governance zone) and the deployment zone are separate processes, so what used to live in their
memory now lives here, append-only like everything else:
  approval_token     the signed token by reference (`token:<uuid>`); written by the approval service, redeemed by the
                     deployment zone, which alone holds the matching PUBLIC key
  token_nonce        used nonces: a token is single use; the INSERT is the atomic "consume"
  approver_record    distinct approvers per rule hash (the gates' input; was an in-memory set)
  guardrail_ack      guardrail flags a human acknowledged for a rule hash (was an in-memory set)
  engine_observation alerts and records the engine saw per rule hash and stage (the monitor's input; written by the
                     engine side, read by the monitor)
"""
from alembic import op

revision = "0009"
down_revision = "0008"

ROLE = "regengine_runtime"
TABLES = ("approval_token", "token_nonce", "approver_record", "guardrail_ack", "engine_observation")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE approval_token (
            token_ref  text PRIMARY KEY CHECK (token_ref ~ '^token:[0-9a-f-]{36}$'),
            token      text NOT NULL CHECK (length(token) BETWEEN 100 AND 8192),
            created_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("""
        CREATE TABLE token_nonce (
            nonce     text PRIMARY KEY CHECK (length(nonce) BETWEEN 8 AND 128),
            rule_hash text NOT NULL CHECK (rule_hash ~ '^sha256:[0-9a-f]{64}$'),
            used_at   timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("""
        CREATE TABLE approver_record (
            rule_hash  text NOT NULL CHECK (rule_hash ~ '^sha256:[0-9a-f]{64}$'),
            approver   text NOT NULL CHECK (length(approver) BETWEEN 1 AND 200),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (rule_hash, approver)
        )""")
    op.execute("""
        CREATE TABLE guardrail_ack (
            rule_hash  text NOT NULL CHECK (rule_hash ~ '^sha256:[0-9a-f]{64}$'),
            flag       text NOT NULL CHECK (length(flag) BETWEEN 1 AND 200),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (rule_hash, flag)
        )""")
    op.execute("""
        CREATE TABLE engine_observation (
            id          bigserial PRIMARY KEY,
            rule_hash   text NOT NULL CHECK (rule_hash ~ '^sha256:[0-9a-f]{64}$'),
            stage       text NOT NULL CHECK (stage ~ '^[a-z0-9-]{1,40}$'),
            alerts      integer NOT NULL CHECK (alerts >= 0),
            records     integer NOT NULL CHECK (records >= 0),
            observed_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("CREATE INDEX engine_observation_lookup ON engine_observation (rule_hash, stage)")
    for t in TABLES:
        op.execute(f"""CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t}
                       FOR EACH ROW EXECUTE FUNCTION forbid_change()""")
        op.execute(f"""CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {t}
                       FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")
    grants = "\n".join(f"EXECUTE format('GRANT SELECT, INSERT ON %I.{t} TO {ROLE}', current_schema());"
                       for t in TABLES)
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                {grants}
                EXECUTE format('GRANT USAGE ON SEQUENCE %I.engine_observation_id_seq TO {ROLE}', current_schema());
            END IF;
        END $$""")
