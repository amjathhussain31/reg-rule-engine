"""Demo server: the approval console over the in-process stores with one drafted case waiting for a decision.

    cd console && npm ci && npm run build && cd ..
    PYTHONPATH=. python tools/demo_console.py          # http://127.0.0.1:8765

Tokens (demo only, printed at start): analyst `demo-analyst` (requested the case), approver `demo-approver`,
auditor `demo-auditor`. The model calls are canned (no LLM), the data is synthetic, nothing is persisted.
"""
import hashlib
import sys
import tempfile
from datetime import date
from pathlib import Path

import uvicorn

from data.generator import generate
from services.agents.applicability import BankProfile
from services.api.app import create_app
from services.api.ports import InlinePort
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.governance.gates import OpaGates
from services.rollout.control import RolloutControl
from services.rollout.core import RolloutStatus, Signals
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore
from tests.agents_helpers import GOOD_8A_RULE, TaskClient, emandate_extraction

ROOT = Path(__file__).resolve().parents[1]
TOKENS = {"demo-analyst": ("ana", ["analyst"]), "demo-approver": ("appr", ["approver"]),
          "demo-auditor": ("aud", ["auditor"])}


def main(port: int = 8765) -> None:
    dist = ROOT / "console" / "dist"
    if not dist.is_dir():
        sys.exit("build the console first: cd console && npm ci && npm run build")
    tmp = Path(tempfile.mkdtemp(prefix="regengine-demo-"))
    reg, audit = InMemoryRegistry(), InMemoryAuditLog()
    store = ParquetSnapshotStore(tmp / "snap")
    create_and_pin(store, reg, "snapshot:demo", generate(5000, seed=3), actor="registrar", audit=audit,
                   synthetic=True, masking="none")
    steps = CaseSteps(CaseDeps(
        registry=reg, audit=audit, documents=DocumentStore(tmp),
        profile=BankProfile(id="B", licence="scheduled_commercial_bank", products=["cards", "upi"], roles=["issuer"]),
        author=TaskClient({"extraction": emandate_extraction, "policy_mapping": {"verdict": "GAP", "cited": []},
                           "rule_authoring": GOOD_8A_RULE}),
        critic=TaskClient({"extraction_critic": {"findings": []}}, model="cloud-fast"),
        backtester=Backtester(store, registry=reg), snapshot_id="snapshot:demo", effective_from=date(2026, 4, 21)))
    inline = InlinePort(steps)
    ctl = RolloutControl()
    users = {hashlib.sha256(t.encode()).hexdigest(): v for t, v in TOKENS.items()}
    app = create_app(users=users, port=inline, registry=reg, audit=audit, upload_root=tmp,
                     rollouts=ctl, console_dir=dist, gates=OpaGates())
    data = (ROOT / "samples" / "rbi" / "emandate-framework-2026.pdf").read_bytes()
    name = "uploads/" + hashlib.sha256(data).hexdigest() + ".pdf"
    (tmp / "uploads").mkdir()
    (tmp / name).write_bytes(data)
    inline.start("demo-case", "RBI-EMANDATE-2026", "ana", name)
    ctl.attach("demo-case", Signals(), RolloutStatus(stage="shadow", state="running"))
    print("tokens:", ", ".join(TOKENS), "| case: demo-case |", f"http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
