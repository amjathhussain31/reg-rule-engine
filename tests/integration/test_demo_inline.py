"""The local demo (tools/demo_local.py, inline backend) runs end to end through the real HTTP API: circular -> 14
obligations -> rule -> backtest -> self-approval refused -> two approvers -> shadow/canary/live -> human rollback ->
audit chain verifies. Docker, Temporal and the console build are NOT involved (see docs/RUN_LOCAL.md for those)."""
import socket

from tools import demo_local


def test_inline_demo_completes_every_stage(capsys):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert demo_local.main(["--backend", "inline", "--exit", "--port", str(port)]) == 0
    out = capsys.readouterr().out
    for expected in ("14 obligations", "HTTP 403: ", "stage=live       state=completed", "engine pointer now: None",
                     "artefact still stored: True", "hash chain verifies: True", "DEMO COMPLETE"):
        assert expected in out, expected
