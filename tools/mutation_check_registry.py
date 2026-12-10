"""Mutation check for the in-memory Registry fake: weaken one rule at a time and confirm the ICD-1 suite fails.

Run from the repo root: `python tools/mutation_check_registry.py`. It restores the file afterwards and exits
non-zero if any weakened version still passes (a gap in the contract suite).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TARGET = Path("services/contracts/fakes/registry.py")
SUPPORT = Path("services/contracts/registry_support.py")  # helpers shared with the PostgreSQL registry
AUTHOR_CHECK = '_identity(decision.approver) == _identity(entry["author"])'

MUTATIONS = [
    ("grounding off", "check_grounding(ob, clause)", "pass"),
    ("rule immutability off", 'existing["hash"] != h', "False"),
    ("self-approval allowed", AUTHOR_CHECK, "False"),
    ("self-approval check case-sensitive", AUTHOR_CHECK, 'decision.approver == entry["author"]'),
    ("receipt hash unchecked", 'receipt.rule_hash != approval["ref"].rule_hash', "False"),
    ("labels can drop", "if label < current:", "if False:"),
    ("deployment on non-approve", 'approval["decision"].decision != "approve"', "False"),
    ("decision hash unchecked", "decision.rule_hash != ref.rule_hash", "False"),
    ("impact pin off", "existing is not None and existing != report", "False"),
    ("pack replace allowed", "existing is not None and existing != pack", "False"),
    ("mapping policy floor off", "Label.INTERNAL if mapping.policy_clause_ids else Label.PUBLIC", "Label.PUBLIC"),
    ("approval case check off", 'approval["case_id"] != case_id', "False"),
    ("receipt status unchecked", 'receipt.status not in ("PUBLISHED", "ACTIVE")', "False"),
    ("later reject ignored", 'any(a["decision"].decision != "approve" for a in newer)', "False"),
    ("labels do not inherit", "if parent in self._own and parent not in seen:", "if False:"),
    ("mapping->rule edge dropped", "self._link(rule_artifact, mapping.id)", "pass"),
    ("rule->obligation edge dropped", '[f"obligation:{okey}"])\n        return RuleRef(rule_id=key[0]',
     '[])\n        return RuleRef(rule_id=key[0]'),
    ("late impact->pack edge dropped", "self._link(pack_id, report.id)", "pass"),
    ("pack may list unknown impacts", "if impact_id not in self._impacts:", "if False:"),
    ("no re-validation", "return model.model_validate(obj.model_dump(warnings=False))", "return obj", SUPPORT),
    ("approval ignores the rule's case", 'entry["case_id"] != case_id', "False"),
    ("identity not normalised", 'unicodedata.normalize("NFKC", name)', "name", SUPPORT),
    ("blank author allowed", "if not _identity(author):", "if False:"),
    ("clause id can be taken over", "if c.id in self._clauses:", "if False:"),
    ("clause may claim another circular", "if c.circular_id != circular.id:", "if False:"),
    ("pack may list another rule's impact", "if self._impacts[impact_id].rule_hash != pack.rule.rule_hash:",
     "if False:"),
    ("pack lineage may differ from its rule", "if pack.lineage.rule != pack.rule:", "if False:"),
    ("pack case may differ from the rule's", 'if pack.case_id != entry["case_id"]:', "if False:"),
]


def main() -> int:
    originals = {p: p.read_text() for p in (TARGET, SUPPORT)}
    survived = []
    try:
        for name, old, new, *rest in MUTATIONS:
            path = rest[0] if rest else TARGET
            original = originals[path]
            if original.count(old) != 1:
                print(f"STALE    {name}: pattern not found exactly once; update this script")
                survived.append(name)
                continue
            path.write_text(original.replace(old, new))
            run = subprocess.run([sys.executable, "-m", "pytest", "tests/contracts", "-q", "-x", "-k", "fake"],
                                 capture_output=True, text=True)
            path.write_text(original)
            caught = run.returncode != 0
            print(("CAUGHT   " if caught else "SURVIVED ") + name)
            if not caught:
                survived.append(name)
    finally:
        for p, text in originals.items():
            p.write_text(text)
    print(f"{len(MUTATIONS) - len(survived)}/{len(MUTATIONS)} caught")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
