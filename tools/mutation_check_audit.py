"""Mutation check for the audit chain (P1.5): each weakening must make the audit tests fail.
Edits the real repo files in place and restores them afterwards (do not edit them while it runs)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["tests/unit/test_audit_chain.py", "tests/db/test_pg_audit.py"]
M7 = "migrations/versions/0007_audit_chain_hardening.py"
# Not mutated: the trigger's own advisory lock. The unique index makes it redundant for safety (a lost race becomes
# a unique violation instead of a wait), so that mutation survives by design (reasoned, not proven).
MUTATIONS = [
    ("services/registry/audit_chain.py", "if row.prev_hash != prev:", "if False:"),
    ("services/registry/audit_chain.py", "if chain_hash(row.prev_hash, row.payload) != row.event_hash:", "if False:"),
    ("services/registry/audit_chain.py", "if expected_head is not None and expected_head != prev:", "if False:"),
    ("services/registry/audit_chain.py", "if last_seq is not None and row.seq <= last_seq:", "if False:"),
    ("services/registry/audit_chain.py", "if row.event_hash is None:", "if False:"),
    ("services/registry/audit_chain.py", '{"v": CHAIN_VERSION, "prev": prev_hash, ', '{"v": CHAIN_VERSION, '),
    ("services/registry/audit_chain.py", '"detail": event.detail}', '"detail": {}}'),
    ("services/registry/audit_chain.py", "sort_keys=True,", "sort_keys=False,"),
    ("services/registry/audit_pg.py", "cur.execute(_LOCK)", "pass"),
    (M7, "IF NEW.prev_hash IS DISTINCT FROM last_hash THEN", "IF false THEN"),
    (M7, "IF NEW.event_hash IS NULL THEN", "IF false THEN"),
    (M7, "IF current_setting('transaction_isolation') <> 'read committed' THEN", "IF false THEN"),
    (M7, "CREATE UNIQUE INDEX audit_event_one_successor ON audit_event (prev_hash) NULLS NOT DISTINCT", "SELECT 1"),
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
