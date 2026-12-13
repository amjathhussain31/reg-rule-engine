"""One-command local demo: circular in -> obligations -> rule -> backtest -> two approvers -> shadow -> canary -> live
-> rollback, every stage printed, driven through the real HTTP API.

    python tools/demo_local.py                     # backend "temporal": the Docker stack + real Temporal workflows
    python tools/demo_local.py --backend inline    # no Docker, no Temporal: same controller and activities in-process
    make demo / make demo-inline                   # the same

What is real and what is scripted (printed again at the start):
- real: ingestion (the RBI e-mandate sample PDF), grounding checks, rule compiler, both evaluators, backtest on a pinned
  synthetic snapshot, maker-checker (Rego through OPA), Ed25519 approval tokens, the sandbox rule engine, the staged
  rollout controller with monitors and verified rollback, the hash-chained audit log.
- scripted: the model answers (extraction, mapping, rule authoring, critic) are canned fixtures so the demo is
  deterministic, offline and needs no API key. Live model runs: `python tools/agents_eval.py`.
- single process on purpose: the API, workers, token vault and sandbox engine share memory (see docs/RUNBOOKS.md,
  "Splitting the workers"). The sandbox engine is a stand-in for a bank rule engine.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from data.generator import generate
from services.agents.applicability import BankProfile
from services.api.app import create_app
from services.api.ports import InlinePort, TemporalPort
from services.approval.tokens import ApprovalService, TokenVault, TokenVerifier
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import RolloutPlan, RolloutStage
from services.deployment.engine import SandboxAdapter, bucket
from services.deployment.service import DeploymentService
from services.governance.gates import OpaGates, find_opa
from services.rollout import activities as ract
from services.rollout.inline import InlineRollouts
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore
from tests.agents_helpers import GOOD_8A_RULE, TaskClient, emandate_extraction

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "rbi" / "emandate-framework-2026.pdf"
API_PORT = 8000
DB_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "dev-only-change-me")
PG_URL = f"postgresql+psycopg://regengine:{DB_PASSWORD}@localhost:5432/regengine"
TOKENS = {  # demo only: token -> (subject, roles)
    "demo-ana": ("ana", ["analyst"]), "demo-ana-approver": ("ana", ["approver"]),
    "demo-asha": ("asha", ["approver"]), "demo-ravi": ("ravi", ["approver"]), "demo-auditor": ("aud", ["auditor"])}
# Real seconds under Temporal (its dev server has no time skipping); the inline backend uses virtual time.
PLAN = RolloutPlan(stages=[
    RolloutStage(name="shadow", percent=0, min_dwell="6s", check_interval="2s"),
    RolloutStage(name="canary-1", percent=1, min_dwell="4s", check_interval="2s"),
    RolloutStage(name="canary-10", percent=10, min_dwell="4s", check_interval="2s"),
    RolloutStage(name="canary-50", percent=50, min_dwell="4s", check_interval="2s"),
    RolloutStage(name="live", percent=100, min_dwell="4s", check_interval="2s"),
], tolerances={"alert_rate_relative": "0.5"})
N = [0]


def say(title: str) -> None:
    N[0] += 1
    print(f"\n[{N[0]:02d}] {title}", flush=True)


def line(text: str) -> None:
    print(f"     {text}", flush=True)


class Traffic:
    """The monitor's view of the sandbox engine: the pinned synthetic transactions replayed at the current stage."""

    def __init__(self, adapter: SandboxAdapter, records: list[dict]):
        self.adapter, self.records = adapter, records

    def observe(self, rule_hash: str, stage: str) -> ract.Observation:
        eng = self.adapter.engine
        a0, s0 = len(eng.alerts), len(eng.shadow_log)
        eng.run(self.records)
        fired = [x for x in eng.alerts[a0:] + eng.shadow_log[s0:] if x[0] == rule_hash]
        if stage.startswith("canary-"):
            pct = int(stage[7:])
            seen = sum(1 for r in self.records if bucket(r.get("customer_id")) < pct)
        else:
            seen = len(self.records)
        return ract.Observation(alerts=len(fired), records=seen, adapter_ok=self.adapter.health().ok)


def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, **kw)


def start_docker_stack() -> None:
    if not shutil.which("docker"):
        sys.exit("docker not found. Install Docker, or run the Docker-free variant: make demo-inline")
    if sh(["docker", "info"]).returncode != 0:
        sys.exit("the Docker daemon is not running. Start Docker Desktop (or the daemon), or use: make demo-inline")
    os.environ.setdefault("GRAFANA_ADMIN_PASSWORD", "demo-only-change-me")
    say("start the stack: postgres+pgvector, temporal, opa, prometheus, grafana")
    r = sh(["docker", "compose", "up", "-d", "postgres", "temporal", "opa", "prometheus", "grafana"])
    if r.returncode != 0:
        sys.exit("docker compose up failed:\n" + r.stderr[-1500:])
    import socket

    def wait(name, test, secs=120):
        t0 = time.time()
        while time.time() - t0 < secs:
            try:
                if test():
                    line(f"{name} ready ({time.time() - t0:.0f}s)")
                    return
            except OSError:
                pass
            time.sleep(1)
        sys.exit(f"{name} did not become ready in {secs}s: docker compose logs {name.split()[0]}")

    def port(p):
        return lambda: socket.create_connection(("127.0.0.1", p), timeout=1).close() or True

    def http(url):
        return lambda: httpx.get(url, timeout=2).status_code < 500
    wait("postgres", lambda: sh(["docker", "compose", "exec", "-T", "postgres", "pg_isready", "-U", "regengine",
                                 "-d", "regengine"]).returncode == 0)
    wait("temporal", port(7233))
    wait("opa", http("http://127.0.0.1:8181/health"))


def migrate() -> None:
    say("run database migrations (alembic upgrade head)")
    r = sh([sys.executable, "-m", "alembic", "upgrade", "head"], env={**os.environ, "DATABASE_URL": PG_URL})
    if r.returncode != 0:
        sys.exit("migrations failed:\n" + (r.stderr or r.stdout)[-1500:])
    line("schema is at head")


class World:
    """Everything the API needs, for either backend."""

    def __init__(self, backend: str, workdir: Path, step_delay: float):
        self.backend, self.workdir = backend, workdir
        if backend == "temporal":
            from services.registry.audit_pg import PostgresAuditLog
            from services.registry.postgres import PostgresRegistry
            self.reg, self.audit = PostgresRegistry(PG_URL), PostgresAuditLog(PG_URL)
            self.gates = OpaGates(url="http://127.0.0.1:8181")
        else:
            self.reg, self.audit = InMemoryRegistry(), InMemoryAuditLog()
            if find_opa():
                self.gates = OpaGates()
            else:
                from tests.helpers import StubGates
                print("WARNING: no `opa` binary found: the maker-checker uses a Python stub of the Rego, not the "
                      "real policy. Install OPA (https://www.openpolicyagent.org) or use the Docker backend.")
                self.gates = StubGates()
        say("seed 6,000 synthetic transactions as a pinned, hashed snapshot (no real data)")
        store = ParquetSnapshotStore(workdir / "snap")
        self.records = generate(6000, seed=3)
        create_and_pin(store, self.reg, "snapshot:demo", self.records, actor="registrar", audit=self.audit,
                       synthetic=True, masking="none")
        line("snapshot:demo registered (synthetic=true, pinned in the registry)")
        self.steps = CaseSteps(CaseDeps(
            registry=self.reg, audit=self.audit, documents=DocumentStore(workdir),
            profile=BankProfile(id="DEMO-BANK", licence="scheduled_commercial_bank", products=["cards", "upi"],
                                roles=["issuer"]),
            author=TaskClient({"extraction": emandate_extraction, "policy_mapping": {"verdict": "GAP", "cited": []},
                               "rule_authoring": GOOD_8A_RULE}),
            critic=TaskClient({"extraction_critic": {"findings": []}}, model="cloud-fast"),
            backtester=Backtester(store, registry=self.reg), snapshot_id="snapshot:demo",
            effective_from=date(2026, 4, 21)))
        key, vault = Ed25519PrivateKey.generate(), TokenVault()
        self.approvals = ApprovalService(key, self.reg, vault, max_stage="shadow")
        self.sandbox = SandboxAdapter()
        self.deploy = DeploymentService(self.reg, self.audit, vault, TokenVerifier(key.public_key()),
                                        {"sandbox": self.sandbox})
        self.ctx = ract.RolloutContext(
            registry=self.reg, audit=self.audit, gates=self.gates, approvers_of=self.approvals.approvers_of,
            acknowledged_of=self.approvals.acknowledged_of, observe=Traffic(self.sandbox, self.records).observe,
            tolerance=__import__("decimal").Decimal("0.9"))   # demo: small clustered canary samples are noisy
        ract.configure(self.ctx)
        if backend == "temporal":
            self._temporal()
        else:
            self.port = InlinePort(self.steps)
            self.rollouts = InlineRollouts(self.deploy, step_delay=step_delay)
        self.app = create_app(users={hashlib.sha256(t.encode()).hexdigest(): v for t, v in TOKENS.items()},
                              port=self.port, registry=self.reg, audit=self.audit, upload_root=workdir,
                              approvals=self.approvals, gates=self.gates, rollouts=self.rollouts, rollout_plan=PLAN,
                              console_dir=ROOT / "console" / "dist")

    def _temporal(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        from temporalio.client import Client

        from services.rollout.temporal_control import TemporalRolloutControl
        from services.rollout.worker import build_rollout_workers
        from services.workflow.temporal import real_activities
        from services.workflow.temporal.worker import ROLES, build_worker
        addr = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
        real_activities.configure(self.steps)
        ready = threading.Event()

        def run():
            async def main():
                client = await Client.connect(addr)
                with ThreadPoolExecutor(max_workers=16) as ex:
                    ws = [build_worker(client, role, ex) for role in ROLES]
                    ws += build_rollout_workers(client, self.ctx, self.deploy, ex, with_workflows=False)
                    ready.set()
                    await asyncio.gather(*(w.run() for w in ws))
            asyncio.run(main())
        threading.Thread(target=run, name="temporal-workers", daemon=True).start()
        if not ready.wait(60):
            sys.exit("could not connect the Temporal workers to " + addr)
        self.port = TemporalPort.connect(addr)
        self.rollouts = TemporalRolloutControl(self.port)


def serve(app, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, name="api", daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.1)
    sys.exit("the API did not start")


class Api:
    def __init__(self, base: str):
        self.c, self.n = httpx.Client(base_url=base, timeout=60), 0

    def call(self, method: str, path: str, who: str, **kw) -> httpx.Response:
        self.n += 1
        return self.c.request(method, path, headers={"Authorization": f"Bearer {who}",
                                                      "Idempotency-Key": f"demo-{self.n}"}, **kw)

    def wait_for(self, what: str, fn, secs: int = 180):
        t0, last = time.time(), None
        while time.time() - t0 < secs:
            v = fn()
            if v is not None:
                return v
            time.sleep(0.5)
        sys.exit(f"timed out waiting for {what} (last: {last})")


def drive(w: World, api: Api, case: str = "demo-case") -> dict:
    say("submit the circular as analyst 'ana': RBI e-mandate framework (samples/rbi/emandate-framework-2026.pdf)")
    data = base64.b64encode(SAMPLE.read_bytes()).decode()
    r = api.call("POST", "/circulars", "demo-ana", json={"case_id": case, "circular_id": "RBI-EMANDATE-2026",
                                                           "content_b64": data})
    line(f"HTTP {r.status_code}: {r.json()}")
    if r.status_code != 202:
        sys.exit("submit failed")

    say("pipeline: ingest -> applicability -> extraction -> policy mapping -> rule draft -> validate -> backtest -> pack")
    st = api.wait_for("PendingApproval", lambda: (lambda s: s if s["stage"] in (
        "PendingApproval", "NotApplicable", "NeedsHuman", "NoObligations", "NoRuleDrafted", "RuleInvalid")
        else None)(api.call("GET", f"/cases/{case}", "demo-asha").json()))
    if st["stage"] != "PendingApproval":
        sys.exit(f"the case stopped at {st['stage']}")
    obs = api.call("GET", f"/cases/{case}/obligations", "demo-asha").json()["obligations"]
    rule = st["rule"]
    imp = api.call("GET", f"/rules/{rule['rule_id']}/versions/{rule['version']}/impact?case_id={case}", "demo-asha").json()
    line(f"circular status: {st['status']}; applicability: {st['applicability']}")
    line(f"{len(obs)} obligations, each with a verbatim span (grounding checked)")
    line(f"rule {rule['rule_id']} v{rule['version']} {rule['rule_hash'][:23]}...  risk tier: {st['risk_tier']}")
    line(f"backtest on snapshot:demo: {imp['records']} records, {imp['fires']} fires (rate {imp['fire_rate']}), "
         f"guardrail flags: {imp['guardrail_flags'] or 'none'}")
    line(f"lineage: {len(st['lineage']['clauses'])} clause(s) -> {len(st['lineage']['obligations'])} obligation(s) -> rule -> impact")
    if imp["fires"] == 0:
        sys.exit("the backtest produced no fires: the monitor has nothing to compare")
    path, body = f"/rules/{rule['rule_id']}/versions/{rule['version']}", {
        "case_id": case, "rule_hash": rule["rule_hash"], "decision": "approve"}

    say("maker-checker: the requester 'ana' (even holding the approver role) tries to approve her own case")
    r = api.call("POST", f"{path}/decision", "demo-ana-approver", json=body)
    line(f"HTTP {r.status_code}: {r.json().get('error', {}).get('message', r.text)[:120]}")
    assert r.status_code == 403, "self-approval must be refused"

    say("first approver 'asha' approves exactly this rule hash")
    r = api.call("POST", f"{path}/decision", "demo-asha", json=body)
    line(f"HTTP {r.status_code}: approval recorded, token reference {r.json().get('approval_ref')} (the signed token "
         f"itself never leaves the governance service)")
    if r.status_code != 200:
        sys.exit(f"approval failed: {r.text}")

    say("second approver 'ravi' grants canary and live authority (signed tokens bound to the rule hash)")
    for stage in ("canary", "live"):
        r = api.call("POST", f"{path}/stage-approval", "demo-ravi", json={
            "case_id": case, "rule_hash": rule["rule_hash"], "stage": stage})
        line(f"{stage}: HTTP {r.status_code}, distinct approvers required by the risk tier: "
             f"{r.json().get('required_approvals', r.text[:100])}")
        if r.status_code != 200:
            sys.exit(f"stage approval failed: {r.text}")

    say("start the rollout: publish to the sandbox engine, then shadow -> canary 1/10/50% -> live (monitored)")
    r = api.call("POST", f"/cases/{case}/rollout", "demo-asha")
    line(f"HTTP {r.status_code}: {r.json()}")
    if r.status_code != 202:
        sys.exit("rollout did not start")
    seen = None

    def progress():
        nonlocal seen
        s = api.call("GET", f"/cases/{case}/rollout", "demo-asha")
        if s.status_code != 200:
            return None
        s = s.json()
        key = (s["stage"], s["state"])
        if key != seen:
            seen = key
            line(f"stage={s['stage']:<10} state={s['state']:<10} {('breaches: ' + '; '.join(s['breaches'])) if s['breaches'] else ''}")
        return s if s["state"] in ("completed", "halted", "rolled_back", "failed", "abandoned") else None
    final = api.wait_for("the rollout to finish", progress)
    if final["state"] != "completed":
        sys.exit(f"rollout ended as {final['state']}: {final.get('breaches') or final.get('error')}")
    line(f"engine pointer for {rule['rule_id']}: {w.sandbox.current(rule['rule_id'])[1].upper()} "
         f"({w.sandbox.current(rule['rule_id'])[0][:23]}...)")

    say("rollback by a human ('ravi'): pointer flip, verified, nothing deleted")
    r = api.call("POST", f"/cases/{case}/rollout/rollback", "demo-ravi")
    line(f"HTTP {r.status_code}")
    if r.status_code != 200:
        sys.exit(f"rollback refused: {r.text}")
    api.wait_for("rolled_back", lambda: (lambda s: s if s["state"] == "rolled_back" else None)(
        api.call("GET", f"/cases/{case}/rollout", "demo-asha").json()))
    line(f"engine pointer now: {w.sandbox.current(rule['rule_id'])}; artefact still stored: "
         f"{rule['rule_hash'] in w.sandbox.engine.artifacts}")

    say("audit trail")
    rep = w.audit.verify()
    line(f"hash chain verifies: {rep.ok}; {rep.count} events; head {str(w.audit.head())[:30]}...")
    return {"case": case, "rule": rule}


def urls(backend: str) -> None:
    say("open these")
    line(f"console (approval UI) : http://127.0.0.1:{API_PORT}/   (sign in with a token below)")
    line(f"API docs              : http://127.0.0.1:{API_PORT}/docs")
    if backend == "temporal":
        line("Temporal UI          : http://localhost:8233  (workflows case-demo-case, rollout-demo-case, rollback-demo-case)")
        line(f"Grafana               : http://localhost:3000  (admin / {os.environ.get('GRAFANA_ADMIN_PASSWORD')}); "
             "NOTE: no metrics exporter exists yet, dashboards are empty")
        line("Prometheus           : http://localhost:9090")
    line("demo tokens (paste into the console): " + ", ".join(f"{t} ({u[0]}: {'/'.join(u[1])})"
                                                           for t, u in TOKENS.items()))
    if not (ROOT / "console" / "dist").is_dir():
        line("console not built yet: cd console && npm ci && npm run build   (then restart the demo)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["temporal", "inline"], default="temporal")
    ap.add_argument("--exit", action="store_true", help="do not keep serving after the run")
    ap.add_argument("--port", type=int, default=8000, help="API and console port (default 8000)")
    a = ap.parse_args(argv)
    global API_PORT
    API_PORT = a.port
    print(__doc__.split("What is real")[0].rstrip())
    print("\nScripted model answers, synthetic data, single process: see the top of tools/demo_local.py.")
    if a.backend == "temporal":
        start_docker_stack()
        migrate()
    workdir = Path(tempfile.mkdtemp(prefix="regengine-demo-"))
    w = World(a.backend, workdir, step_delay=0.4)
    serve(w.app, API_PORT)
    api = Api(f"http://127.0.0.1:{API_PORT}")
    drive(w, api)
    urls(a.backend)
    print("\nDEMO COMPLETE" + ("" if a.exit else "  (serving; Ctrl-C to stop; `docker compose down` to stop the stack)"))
    if not a.exit:
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
