# ruff: noqa: E501
"""Mutation check for the runtime-role privileges (migration 0006): each weakening must make the audit tests fail.
Runs on a temporary copy of the repo files it edits, restoring them afterwards."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["tests/db/test_privileges.py"]
MUTATIONS = [
    ('migrations/versions/0006_runtime_privileges.py', 'GRANT SELECT, INSERT ON ALL TABLES', 'GRANT SELECT, INSERT, UPDATE ON ALL TABLES'),
    ('migrations/versions/0006_runtime_privileges.py', 'GRANT SELECT, INSERT ON ALL TABLES', 'GRANT SELECT, INSERT, DELETE ON ALL TABLES'),
    ('migrations/versions/0006_runtime_privileges.py', 'GRANT SELECT, INSERT ON ALL TABLES', 'GRANT SELECT, INSERT, TRUNCATE ON ALL TABLES'),
    ('migrations/versions/0006_runtime_privileges.py', 'GRANT SELECT, INSERT ON ALL TABLES', 'GRANT SELECT, INSERT, TRIGGER ON ALL TABLES'),
    ('migrations/versions/0006_runtime_privileges.py', 'GRANT SELECT, INSERT ON ALL TABLES', 'GRANT SELECT ON ALL TABLES'),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('REVOKE ALL ON %I.alembic_version FROM {ROLE}', s);", 'pass;'),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('GRANT UPDATE (label, updated_at) ON %I.artifact_label TO {ROLE}', s);", 'pass;'),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('GRANT UPDATE (business_unit) ON %I.case_record TO {ROLE}', s);", 'pass;'),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('GRANT UPDATE (label, updated_at) ON %I.artifact_label TO {ROLE}', s);", "EXECUTE format('GRANT UPDATE ON %I.artifact_label TO {ROLE}', s);"),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('GRANT USAGE ON ALL SEQUENCES IN SCHEMA %I TO {ROLE}', s);", 'pass;'),
    ('migrations/versions/0006_runtime_privileges.py', "EXECUTE format('GRANT USAGE ON SCHEMA %I TO {ROLE}', s);", 'pass;'),
]


def main() -> int:
    survived = 0
    for rel, old, new in MUTATIONS:
        path = ROOT / rel
        original = path.read_text()
        assert old in original, f"mutation target not found: {rel}: {old}"
        path.write_text(original.replace(old, new, 1))
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", *TESTS], cwd=ROOT,
                               capture_output=True, text=True)
        finally:
            path.write_text(original)
        caught = r.returncode != 0
        survived += not caught
        print(("caught   " if caught else "SURVIVED ") + f"{rel}: {old[:60]!r}")
    print(f"{len(MUTATIONS) - survived}/{len(MUTATIONS)} caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
