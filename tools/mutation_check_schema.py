"""Mutation check for the P1.2 schema: weaken one protection at a time in a migration, run tests/db, and require
that the suite FAILS. A mutation that survives means a protection has no test.

Needs DATABASE_URL (a PostgreSQL with the `vector` extension).
Usage: DATABASE_URL=... python tools/mutation_check_schema.py
The mutations are applied to a TEMPORARY COPY of migrations/ (tests/db reads it through REGENGINE_MIGRATIONS_DIR),
so the real files are never edited, even if this script is killed. Every mutation must stay valid SQL, or it would be
"caught" only because the migration itself fails.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Only the schema tests: the registry and audit suites have their own mutation tools, and running all of tests/db
# for every mutation made this job exceed its CI timeout.
SCHEMA_TESTS = ["tests/db/test_schema.py"]
M1, M2, M3 = "0001_core_lineage.py", "0002_labels_audit_downstream.py", "0003_immutability_triggers.py"
M4 = "0004_snapshot_pin.py"

# (migration file, old text, new text, what the weakening does)
MUTATIONS = [
    (M4, "CHECK (synthetic OR label = 'RESTRICTED')", "CHECK (true)", "real data may be pinned below RESTRICTED"),
    (M4, "BEFORE UPDATE OR DELETE ON snapshot_pin", "BEFORE DELETE ON snapshot_pin", "a pin may be changed"),
    (M4, "BEFORE UPDATE OR DELETE ON snapshot_pin", "BEFORE UPDATE ON snapshot_pin", "a pin may be deleted"),
    (M4, "BEFORE TRUNCATE ON snapshot_pin", "BEFORE UPDATE ON snapshot_pin", "a pin may be truncated"),
    (M3, '"rule_version", ', "", "rule_version loses its append-only trigger"),
    (M3, '"approval", ', "", "approval loses its append-only trigger"),
    (M3, '"approval_event", ', "", "approval_event loses its append-only trigger"),
    (M3, '"deployment",', "", "deployment loses its append-only trigger"),
    (M3, '"audit_event", ', "", "audit_event loses its append-only trigger"),
    (M3, '"impact_report", ', "", "impact_report loses its append-only trigger"),
    (M3, '"approval_pack", ', "", "approval_pack loses its append-only trigger"),
    (M3, '"model_call_audit", ', "", "model_call_audit loses its append-only trigger"),
    (M3, '"clause", ', "", "clause becomes changeable (grounding source)"),
    (M3, '"obligation", ', "", "obligation becomes changeable (verbatim span)"),
    (M3, '"mapping", ', "", "mapping becomes changeable"),
    (M3, '"policy_chunk", "artifact_parent"', '"policy_chunk"', "artifact_parent edges may be removed"),
    (M3, '"policy_doc",', "", "policy_doc becomes changeable"),
    (M3, "BU_ONLY = [\"circular\", \"case_record\"]", "BU_ONLY = [\"case_record\"]", "circular becomes changeable"),
    (M3, "IS DISTINCT FROM", "IS NOT DISTINCT FROM", "any column may change next to business_unit"),
    (M3, "when = \"DELETE\" if table in BU_ONLY else \"UPDATE OR DELETE\"", "when = \"UPDATE OR DELETE\"",
     "(equivalent for BU_ONLY tables: kept out of the list)"),
    (M3, "< label_rank(OLD.label)", "< -1", "labels may go down"),
    (M3, "IF NEW.artifact_id <> OLD.artifact_id THEN", "IF false THEN", "a label may move to another artefact"),
    (M3, "IF TG_OP = 'DELETE' THEN", "IF false THEN", "labels may be deleted"),
    (M3, "AND decision = 'approve') THEN", ") THEN", "a deployment may rest on a reject"),
    (M3, "AND e.seq > mine", "AND e.seq > mine + 1000000", "a later reject no longer voids an approve"),
    (M3, "NEW.seq := nextval(pg_get_serial_sequence('approval_event', 'seq'));", "",
     "a caller may choose the event order"),
    (M3, "PERFORM pg_advisory_xact_lock(\n"
         "                hashtextextended(TG_TABLE_SCHEMA || '|' || NEW.rule_hash || '|' || NEW.case_id, 0));",
     "", "a concurrent reject can slip past a deployment"),
    (M3, "IF current_setting('transaction_isolation') <> 'read committed' THEN", "IF false THEN",
     "deployments allowed under REPEATABLE READ"),
    (M3, "IF mine IS NULL THEN", "IF false THEN", "(equivalent while the first-event trigger exists)"),
    (M3, "pin(\"deployment_needs_approve()\")", "pass", "deployment trigger reads a shadowable search_path"),
    (M3, "pin(\"label_only_up()\")", "pass", "label trigger keeps a shadowable search_path"),
    (M3, "pg_catalog, %I, pg_temp", "%I, pg_catalog", "pg_temp is searched first again"),
    (M3, "AFTER INSERT ON approval", "AFTER INSERT ON approval_event", "(skipped below: would break the schema)"),
    (M2, "FOREIGN KEY (rule_id, version, rule_hash, case_id)\n                REFERENCES rule_version "
         "(rule_id, version, rule_hash, case_id),\n            UNIQUE (approval_id",
     "UNIQUE (approval_id", "approval not bound to rule hash and case"),
    (M2, "FOREIGN KEY (approval_id, rule_hash, case_id) REFERENCES approval (approval_id, rule_hash, case_id))",
     "FOREIGN KEY (approval_id) REFERENCES approval (approval_id))", "deployment approval may be for another hash"),
    (M2, "CHECK (status IN ('PUBLISHED', 'ACTIVE'))", "CHECK (true)", "a FAILED receipt may be a deployment"),
    (M2, "CHECK (fires <= records)", "CHECK (true)", "fires may exceed records"),
    (M2, "CHECK (child_id <> parent_id)", "CHECK (true)", "an artefact may be its own parent"),
    (M2, "fire_rate numeric NOT NULL CHECK (fire_rate >= 0 AND fire_rate <= 1)", "fire_rate double precision NOT NULL",
     "fire rate stored as float"),
    (M1, "CHECK (VALUE ~ '^sha256:[0-9a-f]{64}$')", "CHECK (true)", "hash format unchecked"),
    (M1, " AND clause_id NOT LIKE 'clause:%'", "", "raw clause ids may carry the artefact prefix"),
    (M1, "CHECK (modality IN ('MUST', 'MUST_NOT', 'SHOULD', 'MAY'))", "CHECK (true)", "modality unchecked"),
    (M1, "circular_id text NOT NULL REFERENCES circular (circular_id),\n            path",
     "circular_id text NOT NULL,\n            path", "clause may point at no circular"),
    (M1, "rule_hash sha256_hash NOT NULL UNIQUE,", "rule_hash sha256_hash NOT NULL,", "one hash may name two versions"),
    (M1, "FOREIGN KEY (rule_id, case_id) REFERENCES rule (rule_id, case_id),", "",
     "a rule version may sit in another case than its rule"),
    (M1, "fts tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED", "fts tsvector",
     "full-text column not generated"),
]
# Mutations that would break the schema instead of weakening it are not run.
NOT_A_WEAKENING = {"(equivalent for BU_ONLY tables: kept out of the list)", "(skipped below: would break the schema)",
                   "(equivalent while the first-event trigger exists)"}


def run_tests(env: dict[str, str]) -> int:
    cmd = [sys.executable, "-m", "pytest", *SCHEMA_TESTS, "-q", "-x", "-p", "no:cacheprovider"]
    try:
        return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=240).returncode
    except subprocess.TimeoutExpired:
        return 1  # a hang is a failure too (a weakened schema can make a test wait on a lock forever)


def main() -> int:
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL is not set")
        return 2
    caught = survived = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "migrations"
        env = dict(os.environ, REGENGINE_MIGRATIONS_DIR=str(work))
        shutil.copytree(ROOT / "migrations", work, ignore=shutil.ignore_patterns("__pycache__"))
        if run_tests(env) != 0:
            print("baseline suite does not pass; fix that first")
            return 2
        for name, old, new, what in MUTATIONS:
            if what in NOT_A_WEAKENING:
                continue
            path = work / "versions" / name
            original = (ROOT / "migrations" / "versions" / name).read_text()
            if original.count(old) != 1:
                print(f"SKIPPED (pattern not found exactly once in {name}): {what}")
                survived += 1
                continue
            path.write_text(original.replace(old, new))
            failed = run_tests(env) != 0
            path.write_text(original)
            print(("caught   " if failed else "SURVIVED ") + what)
            caught += failed
            survived += not failed
    total = caught + survived
    print(f"{caught}/{total} caught")
    return 0 if survived == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
