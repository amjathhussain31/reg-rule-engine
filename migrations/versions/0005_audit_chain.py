"""audit_event: the database itself keeps the hash chain a single line (no fork, no gap in the links)"""
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    # The application computes event_hash (it needs canonical JSON). The trigger cannot recompute it, but it makes
    # sure that whoever inserts (even by hand) must continue the one chain: prev_hash is the newest event_hash,
    # event_hash is present, and seq is stamped under the same lock, so two writers cannot fork the chain.
    op.execute("""
        CREATE FUNCTION audit_chain_check() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE last_hash text;
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended(current_schema() || '|audit_chain', 0));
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
    op.execute("""CREATE TRIGGER audit_event_chain BEFORE INSERT ON audit_event
                  FOR EACH ROW EXECUTE FUNCTION audit_chain_check()""")
