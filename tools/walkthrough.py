"""Walk through docs/RUN_FULL.md from the terminal and print PASS / FAIL / NEEDS BROWSER for every step.
Needs the app running with `make run AUTH=dev` (bearer tokens; the Keycloak/TOTP login is a browser flow) and
preferably `MODELS=scripted` (no model quota). Uses fresh ids every run.

    PYTHONPATH=. python tools/walkthrough.py [--pdf-dir samples/rbi]
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

from tools.run_case import ROOT, token_for

RESULTS: list[tuple[str, str, str]] = []
RUN = time.strftime("%m%d%H%M%S")


def rec(step: str, verdict: str, note: str) -> None:
    RESULTS.append((step, verdict, note))
    print(f"[{verdict:<13}] {step}: {note}", flush=True)


c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=60)


def call(method: str, path: str, who: str, body=None):
    r = c.request(method, path, json=body, headers={"Authorization": f"Bearer {token_for(who)}",
                                                    "Idempotency-Key": uuid.uuid4().hex})
    try:
        data = r.json() if r.content else {}
    except ValueError:
        data = {"raw": r.text[:200]}
    return r.status_code, data


def wait_stage(case: str, want: set[str], secs: int = 240) -> dict:
    t0, st = time.time(), {}
    while time.time() - t0 < secs:
        st = call("GET", f"/cases/{case}", "asha")[1]
        if st.get("stage") in want:
            return st
        time.sleep(2)
    return st


def submit(pdf: Path, circular: str, case: str):
    body = {"circular_id": circular, "case_id": case, "content_b64": base64.b64encode(pdf.read_bytes()).decode()}
    return call("POST", "/circulars", "ana", body)


def approve_all(case: str, st: dict) -> dict:
    rule = st["rule"]
    h, base = rule["rule_hash"], f"/rules/{rule['rule_id']}/versions/{rule['version']}"
    def stage(who, which):
        return call("POST", f"{base}/stage-approval", who, {"case_id": case, "stage": which, "rule_hash": h})

    def decision(who):
        return call("POST", f"{base}/decision", who, {"case_id": case, "decision": "approve", "rule_hash": h})
    out = {"requester": decision("ana"), "asha": decision("asha"), "asha_canary": stage("asha", "canary"),
           "ravi_canary": stage("ravi", "canary"), "ravi_live": stage("ravi", "live")}
    return out


def follow(case: str, secs: int, spike_at: str | None = None) -> dict:
    t0, spiked, s = time.time(), False, {}
    while time.time() - t0 < secs:
        s = call("GET", f"/cases/{case}/rollout", "asha")[1]
        if spike_at and not spiked and s.get("stage") == spike_at:
            subprocess.run(["make", "feed-spike"], cwd=ROOT, check=True, capture_output=True)
            spiked = True
        if s.get("state") in ("completed", "halted", "rolled_back", "failed", "abandoned"):
            break
        time.sleep(3)
    if spiked:
        subprocess.run(["make", "feed-normal"], cwd=ROOT, check=True, capture_output=True)
    return s


def prom(q: str):
    r = httpx.get("http://localhost:9090/api/v1/query", params={"query": q}, timeout=10).json()["data"]["result"]
    return [(x["metric"], x["value"][1]) for x in r]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-dir", default=str(ROOT / "samples" / "rbi"))
    a = ap.parse_args()
    pdfs = Path(a.pdf_dir)
    ca, cc, cb = f"wa-{RUN}", f"wc-{RUN}", f"wb-{RUN}"

    # 1
    home = httpx.get("http://localhost:8000/", timeout=10)
    realm = httpx.get("http://localhost:8080/realms/regengine", timeout=10)
    rec("1 first sign-in and authenticator setup", "NEEDS BROWSER",
        f"console served ({home.status_code}), realm answers ({realm.status_code}); entering the 6-digit code needs a "
        "phone app. The Keycloak login chain itself was proven in item 4 (requester token: iss, aud, amr=pwd, API 200)")

    # 2 + 3
    code, r = submit(pdfs / "emandate-framework-2026.pdf", f"emandate-{RUN}", ca)
    rec("2 submit the circular as the requester", "PASS" if code == 202 else "FAIL", f"HTTP {code} {r}")
    st = wait_stage(ca, {"PendingApproval", "NoRuleDrafted", "Failed", "NotApplicable"})
    hist = subprocess.run(["docker", "compose", "exec", "-T", "temporal", "temporal", "workflow", "show", "--address",
                           "temporal:7233", "-w", f"case-{ca}", "--output", "json"], cwd=ROOT, capture_output=True,
                          text=True).stdout
    try:
        events = json.loads(hist).get("events", [])
    except ValueError:
        events = []
    acts = sorted({e["activityTaskScheduledEventAttributes"]["activityType"]["name"] for e in events
                   if "activityTaskScheduledEventAttributes" in e})
    ok = st.get("stage") == "PendingApproval" and len(acts) >= 6
    rec("3 watch the case in Temporal", "PASS" if ok else "FAIL",
        f"stage {st.get('stage')}; {len(acts)} activity types in workflow case-{ca}: {', '.join(acts)[:150]}")
    if st.get("stage") != "PendingApproval":
        print("cannot continue without a pending case")
        return 1

    # 4
    pack = call("GET", f"/cases/{ca}/pack", "asha")[1]
    obs = call("GET", f"/cases/{ca}/obligations", "asha")[1].get("obligations", [])
    imp = call("GET", f"/rules/{st['rule']['rule_id']}/versions/{st['rule']['version']}/impact?case_id={ca}", "asha")[1]
    aud = call("GET", f"/audit?case_id={ca}", "aud")[1]
    spans = [o for o in obs if o.get("span")]
    hexhash = re.compile(r"sha256:[0-9a-f]{64}")
    ok = bool(obs) and len(spans) == len(obs) and bool(pack) and bool(imp) and bool(aud.get("verified"))
    rec("4 review the case (evidence, obligations with spans, impact, audit)", "PASS" if ok else "FAIL",
        f"{len(obs)} obligations, {len(spans)} with verbatim span; pack keys {sorted(pack)[:6]}; impact fires "
        f"{imp.get('fires')}/{imp.get('records')} pinned {bool(hexhash.search(json.dumps(imp)))}; "
        f"audit verified={aud.get('verified')}")

    # 5 + 6
    res = approve_all(ca, st)
    rs = lambda k: res[k][0]  # noqa: E731
    leak = bool(re.search(r"[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", json.dumps(res["asha"][1])))
    ref = str(res["asha"][1].get("approval_ref", ""))
    ok5 = rs("requester") == 403 and rs("asha") == 200 and ref.startswith("token:") and not leak
    rec("5 approve as approver 1; requester refused", "PASS" if ok5 else "FAIL",
        f"requester {rs('requester')} (want 403), asha {rs('asha')} with {ref[:14]}..., signed token visible: {leak}")
    need = res["ravi_canary"][1].get("required_approvals")
    ok6 = rs("asha_canary") in (403, 409) and rs("ravi_canary") == 200 and rs("ravi_live") == 200 and need == 2
    rec("6 second approver grants canary and live", "PASS" if ok6 else "FAIL",
        f"asha alone {rs('asha_canary')} (want refusal), ravi canary {rs('ravi_canary')}, live {rs('ravi_live')}, "
        f"required approvers {need}")

    # 7
    code, r = call("POST", f"/cases/{ca}/rollout", "ravi")
    s = follow(ca, 420)
    want = ["shadow", "canary-1", "canary-10", "canary-50", "live"]
    ok = code == 202 and s.get("state") == "completed" and [h for h in s.get("history", []) if h in want] == want
    rec("7 start the rollout and watch the stages", "PASS" if ok else "FAIL",
        f"start {code}; state {s.get('state')}; history {s.get('history')}")

    # 9 (rollback of the completed rollout, human)
    code, r = call("POST", f"/cases/{ca}/rollout/rollback", "asha")
    time.sleep(12)
    s2 = call("GET", f"/cases/{ca}/rollout", "asha")[1]
    aud = call("GET", f"/audit?case_id={ca}", "aud")[1]
    rolled = [e for e in aud.get("events", []) if e["action"] == "deploy.rolled_back"]
    ok = code == 200 and s2.get("state") == "rolled_back" and rolled
    rec("9 roll back a live rule by hand", "PASS" if ok else "FAIL",
        f"rollback HTTP {code}; state {s2.get('state')}; deploy.rolled_back events {len(rolled)}")

    # 8 (spike on a second case)
    submit(pdfs / "emandate-framework-2026.pdf", f"emandate-c-{RUN}", cc)
    stc = wait_stage(cc, {"PendingApproval", "NoRuleDrafted", "Failed"})
    approve_all(cc, stc)
    call("POST", f"/cases/{cc}/rollout", "ravi")
    sc = follow(cc, 420, spike_at="canary-10")
    time.sleep(20)
    alerts = httpx.get("http://localhost:9090/api/v1/alerts", timeout=10).json()["data"]["alerts"]
    firing = [x["labels"]["alertname"] for x in alerts if x["state"] == "firing"]
    res_ana = call("POST", f"/cases/{cc}/rollout/resume", "ana")[0]
    later = call("GET", f"/cases/{cc}/rollout", "asha")[1].get("state")
    call("POST", f"/cases/{cc}/rollout/abandon", "asha")   # a halted rollout waits for a human: end it
    breach = " ".join(sc.get("breaches", []))
    ok = sc.get("state") in ("halted", "rolled_back") and "outside" in breach and "RolloutHalted" in firing \
        and res_ana == 403 and later in ("halted", "rolled_back")
    rec("8 the monitor halts a bad canary by itself", "PASS" if ok else "FAIL",
        f"state {sc.get('state')} at {sc.get('stage')}; breach '{breach}'; alerts firing {firing}; analyst resume "
        f"{res_ana}; still {later} later")

    # 10
    code, _ = submit(pdfs / "upi-lite-offline-amendment-2024.pdf", f"upilite-{RUN}", cb)
    stb = wait_stage(cb, {"NotApplicable", "PendingApproval", "NoRuleDrafted", "Failed"}, 120)
    nobs = len(call("GET", f"/cases/{cb}/obligations", "asha")[1].get("obligations", []))
    ok = stb.get("stage") == "NotApplicable" and stb.get("status") == "subsumed" and nobs == 0
    rec("10 UPI Lite circular is superseded", "PASS" if ok else "FAIL",
        f"submit {code}; stage {stb.get('stage')}, status {stb.get('status')}, parent {stb.get('parent_ref')}, "
        f"{nobs} obligations")

    # 11
    chain = prom("regengine_audit_chain_verified")
    aud = call("GET", f"/audit?case_id={ca}", "aud")[1]
    ok = aud.get("verified") and chain and chain[0][1] == "1"
    rec("11 audit and metrics", "PASS" if ok else "FAIL",
        f"API audit verified={aud.get('verified')} ({aud.get('count')} events); Prometheus chain metric "
        f"{chain[0][1] if chain else None}")

    print("\n" + "=" * 100)
    for s_, v, _ in sorted(RESULTS, key=lambda t: int(t[0].split()[0])):
        print(f"{v:<14} {s_}")
    return 0 if all(v != "FAIL" for _, v, _ in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
