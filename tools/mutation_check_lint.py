"""Mutation check for P2.1: weaken one protection at a time in lint.py, run
the tests for them, and require that the tests FAIL. A surviving mutation means a protection has no test.

The mutations are applied to a TEMPORARY COPY of the repository, so the real files are never edited, even if this
script is killed. Usage: python tools/mutation_check_lint.py
"""
# ruff: noqa: E501  (mutation patterns are long source lines)
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
L = "services/rules/lint.py"
TESTS = ["tests/unit/test_lint.py"]

# (file, old text, new text, what the weakening does)
MUTATIONS = [
    (L, "if m is not None:  # a finite set: is any member on the field's grid?\n        return not any(",
        "if False:\n        return not any(",
        "an overlap is claimed for a literal the field can never hold (amount == 5.001)"),
    (L, "if self.lo is not None and (v < self.lo or (v == self.lo and not self.lo_inc)):\n            return False\n        if self.hi is not None and (v > self.hi or (v == self.hi and not self.hi_inc)):\n            return False\n        return (self.eq",
     "if self.lo is not None and v < self.lo:\n            return False\n        if self.hi is not None and v > self.hi:\n            return False\n        return (self.eq",
     "an exclusive bound admits its own value"),
    (L, "if self.lo is None or v > self.lo or (v == self.lo and not inc):", "if self.lo is None or v > self.lo:",
     "an exclusive bound loses to an inclusive one"),
    (L, "if self.lo == other.lo and self.lo_inc and not other.lo_inc:", "if False:", "'>= 5' counts as inside '> 5'"),
    (L, "if self.hi == other.hi and self.hi_inc and not other.hi_inc:", "if False:", "'<= 5' counts as inside '< 5'"),
    (L, "if not (ra.exact and rb.exact) or ra.dead or rb.dead:", "if ra.dead or rb.dead:",
     "overlap or shadowing is claimed for inexact rules"),
    (L, "region.exact = False\n    else:\n        region.exact = False", "pass\n    else:\n        region.exact = False",
     "an ignored 'or' keeps the region exact"),
    (L, "if all(b.dead for b in branches) and region.dead is None:", "if any(b.dead for b in branches) and region.dead is None:",
     "one impossible 'or' branch kills the rule"),
    (L, "if mine.aggregate is not None or theirs.aggregate is not None:", "if False:",
     "rules with aggregates are compared by their conditions"),
    (L, "theirs.action.queue != mine.action.queue", "False", "rules of different queues are compared"),
    (L, "if not _period_overlaps(mine.effective, theirs.effective):", "if False:", "periods that never meet are compared"),
    (L, "if region_subset(ra, rb) and _period_within(mine.effective, theirs.effective):",
     "if region_subset(ra, rb):", "shadowing ignores the effective period"),
    (L, "if _SEVERITY[theirs.action.severity] >= _SEVERITY[mine.action.severity]:", "if True:",
     "a weaker rule shadows a stronger one"),
    (L, 'if sc.segments:\n        region.constrain("customer.segment"', 'if False:\n        region.constrain("customer.segment"',
     "scope segments are ignored"),
    (L, "c.window.days >= LONG_WINDOW_DAYS", "c.window.days > LONG_WINDOW_DAYS", "the window boundary is off by one"),
    (L, 'if agg.op == "<" and c.agg_value == 0:', "if False:", "count < 0 is not flagged"),
    (L, "left, right, op = right, left, _flip(op)", "left, right, op = right, left, op", "a literal on the left is not flipped"),
    (L, "or theirs.status in _INACTIVE", "", "retired rules are compared"),
    (L, "    if b.dead:  # a rule that can fire is never inside one that cannot\n        return False\n", "", "a live rule is reported inside a dead one"),
    (L, "if (out.doms[name].empty() or _no_representable_value(name, out.doms[name])) and out.dead is None:", "if out.doms[name].empty() and out.dead is None:", "an overlap is claimed in a gap no value can fill"),
    (L, "d = canonical_dict(c)  # normalised", "d = c.rule.model_dump(mode='json', by_alias=True)  # normalised", "duplicates are missed when only the formatting differs"),
]

def run_tests(cwd: Path) -> int:
    cmd = [sys.executable, "-m", "pytest", *TESTS, "-q", "-x", "-p", "no:cacheprovider"]
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=240).returncode
    except subprocess.TimeoutExpired:
        return 1  # a hang counts as a failure


def main() -> int:
    caught = survived = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "*.egg-info", ".venv", "venv", ".pytest_cache", ".ruff_cache", "node_modules"))
        if run_tests(work) != 0:
            print("baseline tests do not pass; fix that first")
            return 2
        for rel, old, new, what in MUTATIONS:
            path = work / rel
            original = (ROOT / rel).read_text()
            if original.count(old) != 1:
                print(f"SKIPPED (pattern not found exactly once in {rel}): {what}")
                survived += 1
                continue
            path.write_text(original.replace(old, new))
            failed = run_tests(work) != 0
            path.write_text(original)
            print(("caught   " if failed else "SURVIVED ") + what)
            caught += failed
            survived += not failed
    print(f"{caught}/{caught + survived} caught")
    return 0 if survived == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
