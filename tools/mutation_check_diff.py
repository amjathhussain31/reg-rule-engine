"""Mutation check for P2.2: weaken one protection at a time in diff.py or service.py, run
the tests for them, and require that the tests FAIL. A surviving mutation means a protection has no test.

The mutations are applied to a TEMPORARY COPY of the repository, so the real files are never edited, even if this
script is killed. Usage: python tools/mutation_check_diff.py
"""
# ruff: noqa: E501  (mutation patterns are long source lines)
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
D, SV = "services/rules/diff.py", "services/rules/service.py"
TESTS = ["tests/unit/test_diff.py"]

# (file, old text, new text, what the weakening does)
MUTATIONS = [
    (D, "if ab and _period_within(ea, eb):", "if ab:", "MORE rows is claimed although the period moved against it"),
    (D, "if ba and _period_within(eb, ea):", "if ba:", "FEWER rows is claimed although the period moved against it"),
    (D, 'startswith(("when", "scope", "effective")) for f in fields)\n    thr', 'startswith(("when", "scope")) for f in fields)\n    thr', "a period change no longer blocks a threshold direction claim"),
    (D, "so it fires on the same rows or fewer", "so it fires less often", "ADDED aggregate claims a strict direction"),
    (D, "so it fires on the same rows or more", "so it fires more often", "REMOVED aggregate claims a strict direction"),
    (D, "more = b.agg_value < a.agg_value", "more = b.agg_value > a.agg_value", "'>=' threshold direction is reversed"),
    (D, "more = b.agg_value > a.agg_value", "more = b.agg_value < a.agg_value", "'<' threshold direction is reversed"),
    (D, 'skip = {"version", "status"}', 'skip = {"version"}', "a status change counts as a change of meaning"),
    (D, "if not (ra.exact and rb.exact):", "if False:", "a direction is claimed for conditions that cannot be compared"),
    (D, "if ab and ba:", "if False:", "equal rows are reported as wider or narrower"),
    (D, "if ab and _period_within(ea, eb):\n        return \"it now looks at MORE", "if ba and _period_within(ea, eb):\n        return \"it now looks at MORE", "wider and narrower are swapped"),
    (D, "and (me.aggregate.op, c.agg_value) != (t.aggregate.op, o.agg_value)):", "and (me.aggregate.op, c.agg_value) == (t.aggregate.op, o.agg_value)):", "equal thresholds are reported as a conflict"),
    (D, "and not intersect(ra, rb).dead", "and True", "disjoint rules are reported as a severity mismatch"),
    (D, "and t.action.severity != me.action.severity:", "and True:", "equal severities are reported as a mismatch"),
    (D, "if t.id == me.id or t.status in _INACTIVE or not _period_overlaps(me.effective, t.effective):", "if t.status in _INACTIVE or not _period_overlaps(me.effective, t.effective):", "older versions of the same rule are conflicts"),
    (D, "if t.id == me.id or t.status in _INACTIVE or not _period_overlaps(me.effective, t.effective):", "if t.id == me.id or not _period_overlaps(me.effective, t.effective):", "retired rules are conflicts"),
    (D, "if t.id == me.id or t.status in _INACTIVE or not _period_overlaps(me.effective, t.effective):", "if t.id == me.id or t.status in _INACTIVE:", "rules never in force together are conflicts"),
    (D, "if (same_queue and me.aggregate and t.aggregate", "if (me.aggregate and t.aggregate", "thresholds on different queues are conflicts"),
    (D, "if t.provenance.obligation == me.provenance.obligation and not _same_text(c, o):", "if t.provenance.obligation == me.provenance.obligation:", "an identical condition is reported as a stale sibling"),
    (D, "if t.provenance.obligation == me.provenance.obligation and not _same_text(c, o):", "if not _same_text(c, o):", "different obligations are reported as the same"),
    (SV, "if rule_hash(compiled) != ref.rule_hash:", "if False:", "a ref with the wrong hash is diffed"),
    (SV, "conflicts=find_conflicts(cb, self._others(cb))", "conflicts=[]", "diff reports no conflicts"),
    (D, "    if rows_changed:\n        # `when` also decides", "    if False:\n        # `when` also decides", "a threshold direction is claimed although the condition changed too"),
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
