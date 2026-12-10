"""snapshot_pin: the registry's own record of a backtest snapshot (hash, label, synthetic flag), append-only"""
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    # A forger who edits and re-hashes a snapshot's meta.json cannot change this row: the backtester compares the two.
    op.execute("""
        CREATE TABLE snapshot_pin (
            snapshot_id text PRIMARY KEY CHECK (snapshot_id ~ '^snapshot:.+'),
            snapshot_hash text NOT NULL CHECK (snapshot_hash ~ '^sha256:[0-9a-f]{64}$'),
            label label_name NOT NULL,
            synthetic boolean NOT NULL,
            expires_at timestamptz,
            pinned_at timestamptz NOT NULL DEFAULT now(),
            CHECK (synthetic OR label = 'RESTRICTED'))""")   # real data is RESTRICTED (spec 5.1)
    op.execute("""CREATE TRIGGER snapshot_pin_append_only BEFORE UPDATE OR DELETE ON snapshot_pin
                  FOR EACH ROW EXECUTE FUNCTION forbid_change()""")
    op.execute("""CREATE TRIGGER snapshot_pin_no_truncate BEFORE TRUNCATE ON snapshot_pin
                  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")
