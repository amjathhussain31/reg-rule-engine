"""Check, before `make run`, that the settings the app needs are present. Prints NAMES only, never values.
Reads them the way compose does (`docker compose config`), so a value from the shell or your git-ignored `.env` counts.

    python tools/run_preflight.py [--models real|scripted]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys


def missing(models: str) -> list[str]:
    r = subprocess.run(["docker", "compose", "--profile", "app", "--profile", "scripted", "config", "--format", "json"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        # compose refuses to render when a required variable has no value (GRAFANA_ADMIN_PASSWORD has no default)
        if "GRAFANA_ADMIN_PASSWORD" in r.stderr:
            return ["GRAFANA_ADMIN_PASSWORD"]
        return [f"compose config failed: {r.stderr[:150]}"]
    svc = json.loads(r.stdout)["services"]
    need = {"keycloak-users": ["KC_REQUESTER_PASSWORD", "KC_APPROVER1_PASSWORD", "KC_APPROVER2_PASSWORD"]}
    if models == "real":
        need["gateway"] = ["LLM_API_KEY"]
    out = []
    for name, vars_ in need.items():
        env = svc.get(name, {}).get("environment", {})
        out += [v for v in vars_ if not str(env.get(v, "")).strip()]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="real", choices=["real", "scripted"])
    miss = missing(ap.parse_args().models)
    if miss:
        print("missing (set them in your git-ignored .env, never in git): " + ", ".join(miss))
        return 2
    print("settings present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
