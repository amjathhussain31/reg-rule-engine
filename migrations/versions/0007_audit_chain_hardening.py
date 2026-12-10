"""audit_event: a prev_hash can have only ONE successor, writes need READ COMMITTED, lock key matches the app's

Guardian review of 0005: under REPEATABLE READ the trigger read an old snapshot after taking the lock, so two writers
could both continue from the same head (a fork). Now (1) the trigger refuses any other isolation level, (2) a unique
index (NULLS NOT DISTINCT, one genesis event) makes a fork impossible whatever the trigger does, (3) the lock key uses
TG_TABLE_SCHEMA, the same key the application takes (current_schema() is pg_catalog inside a pinned function).
"""
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION audit_chain_check() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE last_hash text;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'audit events must be inserted under READ COMMITTED (got %)',
                    current_setting('transaction_isolation');
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(TG_TABLE_SCHEMA || '|audit_chain', 0));
            IF NEW.event_hash IS NULL THEN
                RAISE EXCEPTION 'audit_event needs an event_hash (hash chain)';
            END IF;
            SELECT event_hash INTO last_hash FROM audit_event ORDER BY seq DESC LIMIT 1;
            IF NEW.prev_hash IS DISTINCT FROM last_hash THEN
                RAISE EXCEPTION 'audit_event prev_hash must be the newest event_hash (hash chain)';
            END IF;
            NEW.seq := nextval(pg_get_serial_sequence('audit_event', 'seq'));
            RETURN NEW;
        END $$""")
    op.execute("""
        DO $$ BEGIN
            EXECUTE format('ALTER FUNCTION audit_chain_check() SET search_path = pg_catalog, %I, pg_temp',
                           current_schema());
        END $$""")
    op.execute("CREATE UNIQUE INDEX audit_event_one_successor ON audit_event (prev_hash) NULLS NOT DISTINCT")
