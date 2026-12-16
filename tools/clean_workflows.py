"""Terminate RUNNING Temporal workflows that are test or demo leftovers. Nothing else.

    make clean-workflows            # terminate them
    make clean-workflows DRY=1      # only list what would happen

Why they pile up: a rollout that halted or rolled back waits for a HUMAN (invariant 7: the system never resumes by
itself), so every demo or test rollout that ended that way stays "Running" until someone resumes or abandons it.

Safety rules (all of them must hold, otherwise the workflow is left alone and the reason is printed):
- the workflow id matches a known test/demo pattern (walkthrough `w[abc]-<digits>`, demo cases `emandate-s<n>`,
  `emandate-r<n>`, `emandate-real-<n>`, `upilite-<n>`, ids starting `demo-` or `test-`); a case you submitted
  yourself (any other id, e.g. `case-1`) is NEVER touched;
- it is Running (finished workflows are not touched);
- a RolloutWorkflow is terminated only when it is waiting for a human (state halted / rolled_back / abandoned /
  failed); a rollout still moving through its stages (running) is skipped, because ending it midway would leave a
  canary in place.
Terminating a rollout that already rolled back changes no deployment: the pointer was flipped back earlier.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

TEST_ID = re.compile(r"^(case|rollout|rollback)-(w[abc]-\d+|emandate-s\d+|emandate-r\d+|emandate-real-\d+|"
                     r"upilite-\d+|demo.*|test.*)$")
WAITING_STATES = {"halted", "rolled_back", "abandoned", "failed"}
CLI = ["docker", "compose", "exec", "-T", "temporal", "temporal", "--address", "localhost:7233"]


def temporal(*args: str) -> str:
    r = subprocess.run([*CLI, *args], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"temporal {' '.join(args[:2])} failed: {r.stderr.strip()[:300]}")
    return r.stdout


def decide(workflow_id: str, wtype: str, state: str | None) -> tuple[bool, str]:
    if not TEST_ID.match(workflow_id):
        return False, "not a test/demo id: left alone"
    if wtype == "RolloutWorkflow" and state not in WAITING_STATES:
        return False, f"rollout is still {state or 'of unknown state'}: left alone"
    return True, "test/demo leftover" + (f" ({state}, waiting for a human)" if state else "")


def main(argv: list[str]) -> int:
    dry = "--dry" in argv
    rows = json.loads(temporal("workflow", "list", "--query", 'ExecutionStatus="Running"', "--output", "json") or "[]")
    done = kept = 0
    for row in rows:
        wid, wtype = row["execution"]["workflowId"], row["type"]["name"]
        state = None
        if wtype == "RolloutWorkflow":
            try:
                state = json.loads(temporal("workflow", "query", "-w", wid, "--type", "status", "--output", "json")
                                   )["queryResult"][0]["state"]
            except Exception:  # noqa: BLE001
                state = None
        ok, why = decide(wid, wtype, state)
        print(f"{'TERMINATE' if ok else 'keep     '} {wid:<32} {wtype:<17} {why}")
        if ok and not dry:
            temporal("workflow", "terminate", "-w", wid, "--reason", "clean-workflows: test/demo leftover")
        done, kept = done + ok, kept + (not ok)
    verb = "would terminate" if dry else "terminated"
    print(f"{verb} {done}, kept {kept} running workflow(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
