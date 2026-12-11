"""Run the P5 agents on the gold set against the real provider (Groq, PUBLIC data only) and write the report.

    python tools/agents_eval.py [--only RBI-EMANDATE-2026] [--out docs/eval/agents_v1_report.json]

Needs LLM_API_KEY (read by the gateway adapter, never printed). Free-tier rate limits are absorbed by waiting
(PatientClient); the gateway's own policy, audit and data-class checks run unchanged.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.evaluation.agents_eval import GOLD, evaluate  # noqa: E402
from services.evaluation.live_rig import PatientClient, live_clients  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append")
    ap.add_argument("--out", default="docs/eval/agents_v1_report.json")
    args = ap.parse_args()
    if not os.environ.get("LLM_API_KEY"):
        print("LLM_API_KEY is not set: live evaluation NOT RUN")
        return 2
    gold = json.loads(GOLD.read_text())
    artifacts = [f"circular:{c['id']}" for c in gold["circulars"]]
    artifacts += [f"obligation:OBL-{x}" for x in []]  # obligation ids are content-addressed: labelled below
    t0 = time.time()
    with live_clients("eval-agents-v1", artifacts) as (author, critic, audit):
        labels = audit  # noqa: F841
        a, c = PatientClient(author), PatientClient(critic)
        rep = evaluate(a, c, only=args.only)
        rep["run"] = {"seconds": round(time.time() - t0), "rate_limit_waits": a.retries + c.retries,
                      "model_calls": len(audit.records),
                      "outcomes": {o: sum(r.outcome == o for r in audit.records)
                                   for o in sorted({r.outcome for r in audit.records})},
                      "tokens": sum(r.tokens or 0 for r in audit.records)}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rep, indent=2, sort_keys=True))
    print(json.dumps({"metrics": rep["metrics"], "meets_target": rep["meets_target"], "run": rep["run"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
