"""P8 gate: a reviewer completes a case end to end in a real browser against the real API (in-process stores).
Skipped when the console is not built (`cd console && npm ci && npm run build`) or Playwright for Node is missing."""
import hashlib
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from services.api.app import create_app
from services.rollout.control import RolloutControl
from services.rollout.core import RolloutStatus, Signals
from tests.helpers import default_gates
from tests.integration.test_api import USERS, api, submit  # noqa: F401,F811  (api is a fixture)

CONSOLE = Path(__file__).resolve().parents[2] / "console"


def _playwright_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()
    env = {**os.environ, "NODE_PATH": root}
    r = subprocess.run([node, "-e", "require('playwright')"], capture_output=True, env=env)
    return r.returncode == 0


@pytest.mark.skipif(not (CONSOLE / "dist" / "index.html").exists(), reason="console not built")
@pytest.mark.skipif(not _playwright_ok(), reason="Playwright for Node not available")
def test_reviewer_completes_a_case_in_the_browser(api, tmp_path):  # noqa: F811
    c, reg, audit = api
    assert submit(c).status_code == 202
    ctl = RolloutControl()
    ctl.attach("case-1", Signals(), RolloutStatus(stage="shadow", state="running"))
    users = {hashlib.sha256(t.encode()).hexdigest(): v for t, v in USERS.items()}
    app = create_app(users=users, port=c.port, registry=reg, audit=audit, upload_root=tmp_path, rollouts=ctl,
                     gates=default_gates(), console_dir=CONSOLE / "dist")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    try:
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()
        out = subprocess.run(["node", str(CONSOLE / "e2e" / "gate.mjs"), f"http://127.0.0.1:{port}", "tok-approver",
                              "tok-analyst"], capture_output=True, text=True, timeout=120,
                             env={**os.environ, "NODE_PATH": root})
        assert out.returncode == 0 and "GATE OK" in out.stdout, out.stdout + out.stderr
    finally:
        server.should_exit = True
        th.join(timeout=10)
    case = c.get("/cases/case-1", headers={"Authorization": "Bearer tok-auditor"}).json()
    assert case["stage"] == "Approved"
    assert ctl.signals["case-1"].halt is True
