"""Governance gates at runtime (P7.1): the SAME Rego files that `opa test` checks in CI decide at runtime.

`OpaGates` calls the pinned `opa` binary (`opa eval`, no network, read-only bundle) or, when OPA_URL is set, an OPA
server. Fail closed: any error, timeout or missing result is a denial with a reason, never an allow.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from services.contracts.models import GateResult

POLICIES = Path(__file__).resolve().parents[2] / "policies" / "opa"


class OpaUnavailable(RuntimeError):
    pass


def find_opa() -> str | None:
    return os.environ.get("OPA_BIN") or shutil.which("opa")


class OpaGates:
    def __init__(self, opa_bin: str | None = None, policies: Path = POLICIES, timeout_s: float = 10.0):
        self.bin = opa_bin or find_opa()
        self.policies, self.timeout = policies, timeout_s

    def query(self, query: str, input_doc: dict):
        if not self.bin:
            raise OpaUnavailable("opa binary not found (set OPA_BIN)")
        bundle = [str(p) for p in sorted(self.policies.glob("*.rego")) if not p.name.endswith("_test.rego")]
        args = [self.bin, "eval", "--format", "json", "--stdin-input", *sum((["-d", b] for b in bundle), []), query]
        try:
            out = subprocess.run(args, input=json.dumps(input_doc), capture_output=True, text=True,
                                 timeout=self.timeout, check=True)
            res = json.loads(out.stdout)["result"]
            return res[0]["expressions"][0]["value"] if res else None
        except (subprocess.SubprocessError, OSError, KeyError, IndexError, ValueError) as e:
            raise OpaUnavailable(f"opa eval failed ({type(e).__name__})") from None

    def maker_checker(self, case: dict, actor: dict, decision: str) -> tuple[bool, list[str]]:
        return self._decide("data.regengine.maker_checker", {"case": case, "actor": actor, "decision": decision})

    def prod_gate(self, doc: dict) -> GateResult:
        try:
            v = self.query("data.regengine.prod_gates", doc) or {}
            tier = self.query("data.regengine.risk_tiers", doc) or {}
            return GateResult(allow=bool(v.get("allow")), reasons=sorted(v.get("deny", [])),
                              risk_tier=tier.get("tier", "high"), required_approvals=tier.get("required_approvals", 2))
        except OpaUnavailable as e:
            return GateResult(allow=False, reasons=[str(e)], risk_tier="high", required_approvals=2)

    def gateway_routes(self, cfg: dict) -> tuple[bool, list[str]]:
        return self._decide("data.regengine.gateway_routes", cfg)

    def _decide(self, pkg: str, doc: dict) -> tuple[bool, list[str]]:
        try:
            v = self.query(pkg, doc) or {}
        except OpaUnavailable as e:
            return False, [str(e)]
        return bool(v.get("allow")), sorted(v.get("deny", []))
