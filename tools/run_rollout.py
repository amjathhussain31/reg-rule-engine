"""Drive an approved-by-humans rollout through the running app from the terminal (same calls as the console).
Needs the API in `AUTH_MODE=dev-tokens` (the Keycloak/TOTP login is a browser flow).

    AUTH_MODE=dev-tokens docker compose --profile app up -d api
    python tools/run_case.py samples/rbi/emandate-framework-2026.pdf --case CASE --circular NEW-ID
    python tools/run_rollout.py CASE [--spike-at canary-10]

Approvals: first approver `asha` (publish authority), second approver `ravi` (canary and live authority); the requester
`ana` is refused. With --spike-at STAGE the synthetic traffic drifts when the rollout reaches STAGE: the monitor must
halt and roll back on its own, and nothing resumes without a human (invariant 7).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
import uuid

import httpx

from tools.run_case import ROOT, token_for  # noqa: F401


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("case")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--spike-at", default=None, help="stage name, e.g. canary-10")
    ap.add_argument("--wait", type=int, default=900)
    a = ap.parse_args()
    c = httpx.Client(base_url=a.api, timeout=60)

    def call(method, path, who, body=None):
        r = c.request(method, path, json=body, headers={"Authorization": f"Bearer {token_for(who)}",
                                                        "Idempotency-Key": uuid.uuid4().hex})
        return r.status_code, (r.json() if r.content else {})

    st = call("GET", f"/cases/{a.case}", "asha")[1]
    rule, h = st["rule"], st["rule"]["rule_hash"]
    base = f"/rules/{rule['rule_id']}/versions/{rule['version']}"
    print(f"case {a.case}: stage={st['stage']} rule={rule['rule_id']} v{rule['version']} {h[:19]}...")
    code, _ = call("POST", f"{base}/decision", "ana", {"case_id": a.case, "decision": "approve", "rule_hash": h})
    print(f"requester ana approves her own case -> HTTP {code} (must be 403)")
    code, r = call("POST", f"{base}/decision", "asha", {"case_id": a.case, "decision": "approve", "rule_hash": h})
    print(f"approver asha approves -> HTTP {code} {r.get('approval_ref', r)}")
    for stage in ("canary", "live"):
        code, r = call("POST", f"{base}/stage-approval", "ravi", {"case_id": a.case, "stage": stage, "rule_hash": h})
        need = r.get("required_approvals")
        print(f"approver ravi grants {stage} -> HTTP {code} (distinct approvers required: {need})")
        if code != 200:
            sys.exit(f"stage approval failed: {r}")
    code, r = call("POST", f"/cases/{a.case}/rollout", "asha")
    print(f"start rollout -> HTTP {code} {r}")
    last, spiked, t0 = None, False, time.time()
    while time.time() - t0 < a.wait:
        s = call("GET", f"/cases/{a.case}/rollout", "asha")[1]
        key = (s.get("state"), s.get("stage"))
        if key != last:
            last = key
            print(f"  [{int(time.time() - t0):>3}s] state={s.get('state')} stage={s.get('stage')} "
                  f"history={s.get('history')} breaches={s.get('breaches')}")
        if a.spike_at and not spiked and s.get("stage") == a.spike_at:
            subprocess.run(["make", "feed-spike"], cwd=ROOT, check=True, capture_output=True)
            spiked = True
            print(f"  >>> traffic drift injected while the rollout is in {a.spike_at}")
        if s.get("state") in ("completed", "halted", "rolled_back", "failed", "abandoned"):
            break
        time.sleep(3)
    if spiked:
        subprocess.run(["make", "feed-normal"], cwd=ROOT, check=True, capture_output=True)
    print("final:", call("GET", f"/cases/{a.case}/rollout", "asha")[1])


if __name__ == "__main__":
    main()
