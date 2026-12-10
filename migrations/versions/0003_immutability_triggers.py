"""triggers: immutable lineage and audit tables, labels only go up, a deployment needs the latest decision approve"""
from alembic import op

revision = "0003"
down_revision = "0002"

# Rows are never updated or deleted, and tables are never truncated.
IMMUTABLE = ["rule_version", "impact_report", "approval_pack", "approval", "approval_event", "deployment",
             "audit_event", "model_call_audit", "clause", "obligation", "mapping", "rule", "policy_doc",
             "policy_chunk", "artifact_parent"]
# Only business_unit may change later (row-level security arrives with Keycloak, P7.2). Never deleted or truncated.
BU_ONLY = ["circular", "case_record"]


def pin(signature: str) -> None:
    """Fix the function's search_path at migration time. Without it a session could shadow a table with a
    pg_temp table of the same name and make the trigger read the wrong data. pg_temp goes LAST on purpose."""
    op.execute(f"""
        DO $$ BEGIN
            EXECUTE format('ALTER FUNCTION {signature} SET search_path = pg_catalog, %I, pg_temp', current_schema());
        END $$""")


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% on % is not allowed (append-only)', TG_OP, TG_TABLE_NAME;
        END $$""")
    pin("forbid_change()")
    for table in IMMUTABLE + BU_ONLY:
        when = "DELETE" if table in BU_ONLY else "UPDATE OR DELETE"
        op.execute(f"""CREATE TRIGGER {table}_append_only BEFORE {when} ON {table}
                       FOR EACH ROW EXECUTE FUNCTION forbid_change()""")
        op.execute(f"""CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table}
                       FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")

    op.execute("""
        CREATE FUNCTION only_business_unit_may_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (to_jsonb(NEW) - 'business_unit') IS DISTINCT FROM (to_jsonb(OLD) - 'business_unit') THEN
                RAISE EXCEPTION 'UPDATE on % may change business_unit only', TG_TABLE_NAME;
            END IF;
            RETURN NEW;
        END $$""")
    pin("only_business_unit_may_change()")
    for table in BU_ONLY:
        op.execute(f"""CREATE TRIGGER {table}_bu_only BEFORE UPDATE ON {table}
                       FOR EACH ROW EXECUTE FUNCTION only_business_unit_may_change()""")

    op.execute("""
        CREATE FUNCTION label_rank(l text) RETURNS int LANGUAGE sql IMMUTABLE STRICT AS $$
            SELECT CASE l WHEN 'PUBLIC' THEN 0 WHEN 'INTERNAL' THEN 1 WHEN 'RESTRICTED' THEN 2 END $$""")
    pin("label_rank(text)")
    op.execute("""
        CREATE FUNCTION label_only_up() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'DELETE on % is not allowed (labels never go away)', TG_TABLE_NAME;
            END IF;
            IF NEW.artifact_id <> OLD.artifact_id THEN
                RAISE EXCEPTION 'a label cannot be moved to another artefact (% to %)', OLD.artifact_id,
                    NEW.artifact_id;
            END IF;
            IF label_rank(NEW.label) < label_rank(OLD.label) THEN
                RAISE EXCEPTION 'label of % cannot go down (% to %)', OLD.artifact_id, OLD.label, NEW.label;
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$""")
    pin("label_only_up()")
    op.execute("""CREATE TRIGGER artifact_label_only_up BEFORE UPDATE OR DELETE ON artifact_label
                  FOR EACH ROW EXECUTE FUNCTION label_only_up()""")
    op.execute("""CREATE TRIGGER artifact_label_no_truncate BEFORE TRUNCATE ON artifact_label
                  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()""")

    # Decision order must not be forgeable: seq and recorded_at are stamped here, whatever the caller supplies
    # (GENERATED ALWAYS alone is not enough: OVERRIDING SYSTEM VALUE bypasses it). The advisory lock serialises
    # events and deployments per (schema, rule hash, case), so a concurrent reject cannot slip past a deployment
    # (under READ COMMITTED: the deployment trigger refuses any other isolation level).
    op.execute("""
        CREATE FUNCTION approval_event_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE h text; c text;
        BEGIN
            SELECT rule_hash, case_id INTO h, c FROM approval WHERE approval_id = NEW.approval_id;
            PERFORM pg_advisory_xact_lock(hashtextextended(TG_TABLE_SCHEMA || '|' || h || '|' || c, 0));
            NEW.seq := nextval(pg_get_serial_sequence('approval_event', 'seq'));
            NEW.recorded_at := now();
            RETURN NEW;
        END $$""")
    pin("approval_event_stamp()")
    op.execute("""CREATE TRIGGER approval_event_stamp BEFORE INSERT ON approval_event
                  FOR EACH ROW EXECUTE FUNCTION approval_event_stamp()""")

    # Every approval gets its first event automatically; later re-recordings add events by hand (P1.3).
    op.execute("""
        CREATE FUNCTION approval_first_event() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO approval_event (approval_id) VALUES (NEW.approval_id);
            RETURN NEW;
        END $$""")
    pin("approval_first_event()")
    op.execute("""CREATE TRIGGER approval_first_event AFTER INSERT ON approval
                  FOR EACH ROW EXECUTE FUNCTION approval_first_event()""")

    # The foreign keys already tie a deployment to an approval with the same rule version, hash and case. This checks
    # that the approval is an approve AND that no later decision (reject or changes) on the same rule hash and case
    # has overridden it (invariant 4; same rule as the in-memory fake).
    op.execute("""
        CREATE FUNCTION deployment_needs_approve() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE mine bigint;
        BEGIN
            -- Under REPEATABLE READ or SERIALIZABLE this function would read the statement's older snapshot and
            -- miss a reject that committed while it waited for the lock. Only READ COMMITTED is safe here.
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'deployments must be inserted under READ COMMITTED (got %)',
                    current_setting('transaction_isolation');
            END IF;
            PERFORM pg_advisory_xact_lock(
                hashtextextended(TG_TABLE_SCHEMA || '|' || NEW.rule_hash || '|' || NEW.case_id, 0));
            IF NOT EXISTS (SELECT 1 FROM approval WHERE approval_id = NEW.approval_id AND decision = 'approve') THEN
                RAISE EXCEPTION 'deployment % needs an approve decision, % is not one', NEW.deployment_id,
                    NEW.approval_id;
            END IF;
            SELECT max(seq) INTO mine FROM approval_event WHERE approval_id = NEW.approval_id;
            IF mine IS NULL THEN
                RAISE EXCEPTION 'approval % has no recorded event', NEW.approval_id;
            END IF;
            IF EXISTS (SELECT 1 FROM approval_event e JOIN approval a ON a.approval_id = e.approval_id
                       WHERE a.case_id = NEW.case_id AND a.rule_id = NEW.rule_id AND a.version = NEW.version
                         AND a.rule_hash = NEW.rule_hash AND a.decision <> 'approve' AND e.seq > mine) THEN
                RAISE EXCEPTION 'a later decision on this rule overrides approval %', NEW.approval_id;
            END IF;
            RETURN NEW;
        END $$""")
    pin("deployment_needs_approve()")
    op.execute("""CREATE TRIGGER deployment_needs_approve BEFORE INSERT ON deployment
                  FOR EACH ROW EXECUTE FUNCTION deployment_needs_approve()""")
