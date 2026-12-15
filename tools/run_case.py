"""Submit a circular to the running API and follow the case (the same calls the console makes).

    python tools/run_case.py samples/rbi/emandate-framework-2026.pdf --case e-mandate-1 [--as ana] [--api URL]

Tokens come from .run/secrets/dev_tokens.json (written by tools/run_bootstrap.py, git-ignored); they are never printed.
Prints each stage change, then the obligations with their verbatim source spans.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SETTLED = {"PendingApproval", "NotApplicable", "Failed", "Rejected", "Approved", "ChangesRequested", "Superseded",
           "NotDraftable", "NoRuleDrafted"}


def token_for(subject: str) -> str:
    doc = json.loads((ROOT / ".run" / "secrets" / "dev_tokens.json").read_text())["tokens"]
    for tok, (sub, _roles) in doc.items():
        if sub == subject:
            return tok
    sys.exit(f"no dev token for {subject!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--case", required=True)
    ap.add_argument("--circular", default=None)
    ap.add_argument("--as", dest="user", default="ana")
    ap.add_argument("--reader", default="asha", help="approver who reads the obligations")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--wait", type=int, default=600)
    a = ap.parse_args()
    data = Path(a.pdf).read_bytes()
    circular = a.circular or Path(a.pdf).stem
    h = lambda who: {"Authorization": f"Bearer {token_for(who)}"}  # noqa: E731
    c = httpx.Client(base_url=a.api, timeout=60)
    key = hashlib.sha256(f"{a.case}:{circular}".encode()).hexdigest()[:32]
    r = c.post("/circulars", headers={**h(a.user), "Idempotency-Key": key},
               json={"circular_id": circular, "case_id": a.case, "content_b64": base64.b64encode(data).decode()})
    print(f"submit as {a.user}: HTTP {r.status_code} {r.json()}")
    last, t0 = None, time.time()
    while time.time() - t0 < a.wait:
        st = c.get(f"/cases/{a.case}", headers=h(a.user)).json()
        if st.get("stage") != last:
            last = st.get("stage")
            print(f"  [{int(time.time() - t0):>3}s] stage={last} status={st.get('status')} "
                  f"applicability={st.get('applicability')}")
        if last in SETTLED:
            break
        time.sleep(3)
    print(json.dumps({k: v for k, v in st.items() if k in ("status", "risk_tier", "rule", "rule_hash", "pack_id")},
                     indent=2))
    obs = c.get(f"/cases/{a.case}/obligations", headers=h(a.reader))
    if obs.status_code == 200:
        items = obs.json()["obligations"]
        print(f"\n{len(items)} obligations (read as {a.reader}):")
        for o in items:
            print(f"- {o['id']} clause={o['clause_id']} {o['modality']} actor={o['actor']} "
                  f"automatable={o['automatable']}\n    SPAN: {o['span']!r}")
    else:
        print("obligations:", obs.status_code, obs.text[:200])


if __name__ == "__main__":
    main()
