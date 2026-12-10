"""Mutation check for the PostgreSQL Registry: weaken one protection at a time in services/registry/postgres.py, run
the ICD-1 suite (real database half) and the Postgres tests, and require that they FAIL.

Needs DATABASE_URL (a PostgreSQL with the `vector` extension). The mutations are applied to a TEMPORARY COPY of the
repository, so the real file is never edited, even if this script is killed. Usage: python tools/mutation_check_pg_registry.py
"""
# ruff: noqa: E501  (mutation patterns are long source lines)
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PG = "services/registry/postgres.py"
TESTS = ["tests/contracts", "tests/db/test_pg_registry.py"]

# (old text, new text, what the weakening does)
# Not listed on purpose (equivalent mutants: a second guard gives the same error type; reasoned, not each proven):
#   `twin` check (rule_version.rule_hash is UNIQUE); obligation redefinition (the insert path compares again);
#   clause takeover (clause primary key); deployment on a reject and a later reject (the deployment trigger raises the same
#   ApprovalInvalid); impact for an unknown rule (foreign key gives NotFound); the DataError mapping (assert_storable
#   already refuses what the database would, so it is a last line of defence with no input that reaches it).
MUTATIONS = [
    ('set_json_loads(_loads, conn)', 'pass', "jsonb numbers come back as float"),
    ('if actual != stored_hash:', 'if False:', "a rule changed behind the registry's back is served"),
    ('if stored_hash != ref.rule_hash:', 'if False:', "a reference with the wrong hash is accepted"),
    ('if owner != case_id:', 'if False:', "a rule id can move to another case"),
    ('if existing[0] != h:', 'if False:', "a rule version can be redefined"),
    ('if label < current:', 'if False:', "labels can go down"),
    ('"JOIN anc ON p.child_id = anc.id) "', '"JOIN anc ON p.child_id = anc.id AND false) "', "labels ignore the derived-from graph"),
    ('SELECT %s::text UNION SELECT p.parent_id', 'SELECT %s::text UNION ALL SELECT p.parent_id', "a label cycle loops forever"),
    ('check_grounding(ob, clause)', 'pass', "ungrounded obligations are stored"),
    ('assert_plain_json(ob.condition, "obligation condition")', 'pass', "floats are accepted in an obligation condition"),
    ('assert_plain_json(ob.extraction, "obligation extraction")', 'pass', "floats are accepted in an obligation extraction"),
    ('if stored.model_copy(update={"label": circular.label}) != circular:', 'if False:', "a circular can be redefined"),
    ('if c.id in seen or c.id.startswith("clause:"):', 'if False:', "duplicate clause ids are accepted"),
    ('if existing is not None and existing != mapping:', 'if False:', "a mapping can be redefined"),
    ('if ImpactReport.model_validate(row[0]) != report:', 'if False:', "an impact report can be replaced under one id"),
    ('if ApprovalPack.model_validate(row[0]) != pack:', 'if False:', "an approval pack can be replaced under one id"),
    ('if row[0] != pack.rule.rule_hash:', 'if False:', "a pack can list another rule's impact"),
    ('if pack.case_id != rule_case:', 'if False:', "a pack can name another case"),
    ('if rule_case != case_id:', 'if False:', "a rule can be approved in another case"),
    ('if decision.rule_hash != ref.rule_hash:', 'if False:', "a decision on another hash is recorded"),
    ('identity(decision.approver) == identity(author)', 'False', "the author can approve their own rule"),
    ('cur.execute("INSERT INTO approval_event (approval_id) VALUES (%s)", (aid,))', 'pass', "re-recording a decision does not move it to the front"),
    ('if receipt.rule_hash != a_hash:', 'if False:', "a receipt for another hash is accepted"),
    ('if receipt.status not in ("PUBLISHED", "ACTIVE"):', 'if False:', "a FAILED receipt counts as a deployment"),
    ('floor = Label.INTERNAL if mapping.policy_clause_ids else Label.PUBLIC', 'floor = Label.PUBLIC', "a mapping that cites policies can be public"),
    ('self._link(cur, pack_id, report.id)', 'pass', "a pack does not inherit the label of a later impact"),
    ('"ORDER BY mapping_id"', '"ORDER BY mapping_id DESC"', "lineage order is not stable"),
    ('assert_result_hash(report)\n\n        def work(cur):', 'def work_unused(cur): pass\n\n        def work(cur):', "an impact report with a wrong result_hash is stored"),
    ('if clash is not None:', 'if False:', "two different results are stored for one rule, snapshot and engine"),
    ('if columns != tuple(row[1:]) or not verify_result_hash(report):', 'if False:', "a changed impact report is served"),
    ('self._rule_row(cur, RuleRef(rule_id=rule_id, version=version, rule_hash=a_hash))  # re-hash: S1', 'pass', "a tampered rule can be recorded as deployed"),
    ('self._rule_row(cur, RuleRef(rule_id=rid, version=ver, rule_hash=report.rule_hash))', 'pass', "a result is stored for tampered rule content"),
    ('if stored.model_copy(update={"label": ob.label}) != ob:\n                        raise', 'if False:\n                        raise', "a concurrent obligation with other content passes"),
    ('if stored != decision.comment:', 'if False:', "a decision is silently re-recorded with another comment"),
    ('if same is None:', 'if False:', "a deployment is silently re-recorded with another status"),
    ('!= case_id:\n                raise errors.Conflict(f"mapping {mapping.id} belongs to another case")', '!= case_id and False:\n                raise errors.Conflict(f"mapping {mapping.id} belongs to another case")', "a mapping can move to another case"),
    ('label=self._label_of(cur, f"obligation:{key}"))', 'label=self._own_label(cur, f"obligation:{key}"))', "an obligation shows only its own label"),
    ('check_grounding(found, self._read_clause(cur, found.clause_id))', 'pass', "an edited obligation span is served as grounded"),
    ('if len(ids_) > _MAX_IDS:', 'if False:', "an unbounded id list is accepted"),
    ('if self._read_pin(cur, pin.snapshot_id) != pin:', 'if False:', "a snapshot pin can be redefined"),
    ('if not pin.synthetic and pin.label < Label.RESTRICTED:', 'if False:', "real data can be pinned below RESTRICTED"),
    ('if not _SCHEMA_NAME.match(schema):', 'if False:', "a schema name is not validated"),
]


def run_tests(work: Path) -> int:
    env = {**os.environ, "REGENGINE_REQUIRE_DB": "1"}
    return subprocess.run([sys.executable, "-m", "pytest", *TESTS, "-q", "-x", "-p", "no:warnings"],
                          cwd=work, env=env, capture_output=True).returncode


def main() -> int:
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL is not set")
        return 2
    caught = survived = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "*.egg-info", ".venv", "venv", ".pytest_cache", ".ruff_cache", "node_modules"))
        if run_tests(work) != 0:
            print("baseline tests do not pass; fix that first")
            return 2
        original = (ROOT / PG).read_text()
        for old, new, what in MUTATIONS:
            if original.count(old) != 1:
                print(f"STALE    {what}: pattern not found exactly once; update this script")
                survived += 1
                continue
            (work / PG).write_text(original.replace(old, new))
            failed = run_tests(work) != 0
            (work / PG).write_text(original)
            print(("caught   " if failed else "SURVIVED ") + what)
            caught += failed
            survived += not failed
    print(f"{caught}/{caught + survived} caught")
    return 0 if survived == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
