"""P8: the API endpoints the approval console needs: case list, evidence pack, rollout human controls."""
import hashlib

from fastapi.testclient import TestClient

from services.api.app import create_app
from services.rollout.control import RolloutControl
from services.rollout.core import RolloutStatus, Signals
from tests.helpers import default_gates
from tests.integration.test_api import USERS, H, api, submit  # noqa: F401,F811  (api is a fixture)


def test_case_list_pack_and_roles(api):  # noqa: F811
    c, *_ = api
    assert c.get("/cases").status_code == 401
    assert c.get("/cases", headers=H("tok-owner")).status_code == 403
    submit(c)
    rows = c.get("/cases", headers=H("tok-approver")).json()["cases"]
    assert rows[0]["case_id"] == "case-1" and rows[0]["stage"] == "PendingApproval"
    pack = c.get("/cases/case-1/pack", headers=H("tok-approver")).json()
    assert pack["id"].startswith("pack:") and pack["lineage"]["obligations"]
    assert c.get("/cases/case-1/pack", headers=H("tok-analyst")).status_code == 403
    assert c.get("/cases/none/pack", headers=H("tok-approver")).status_code == 404


def test_rollout_controls_need_an_approver_and_are_audited(api, tmp_path):  # noqa: F811
    c, reg, audit = api
    ctl = RolloutControl()
    sig, st = Signals(), RolloutStatus(stage="canary-1", state="running")
    ctl.attach("case-1", sig, st)
    users = {hashlib.sha256(t.encode()).hexdigest(): v for t, v in USERS.items()}
    k = TestClient(create_app(users=users, port=c.port, registry=reg, audit=audit, upload_root=tmp_path,
                              rollouts=ctl, gates=default_gates()))
    url = "/cases/case-1/rollout/halt"
    assert k.post(url, headers={**H("tok-analyst"), "Idempotency-Key": "a"}).status_code == 403
    assert k.post(url, headers=H("tok-approver")).status_code == 400            # idempotency key required
    r = k.post(url, headers={**H("tok-approver"), "Idempotency-Key": "a"})
    assert r.status_code == 200 and sig.halt is True
    assert k.post("/cases/case-1/rollout/resume", headers={**H("tok-approver"), "Idempotency-Key": "b"}
                  ).status_code == 409                                          # nothing halted yet
    st.state = "rolled_back"
    assert k.post("/cases/case-1/rollout/resume", headers={**H("tok-approver"), "Idempotency-Key": "c"}
                  ).status_code == 200 and sig.resume is True
    assert k.post("/cases/case-1/rollout/explode", headers={**H("tok-approver"), "Idempotency-Key": "d"}
                  ).status_code == 400
    assert k.get("/cases/case-1/rollout", headers=H("tok-auditor")).json()["state"] == "rolled_back"
    trail = k.get("/audit", headers=H("tok-auditor")).json()
    assert trail["verified"] and {"stage.rollout_halt_requested", "stage.rollout_resume_requested"} <= {
        e["action"] for e in trail["events"]}


def test_oversized_bodies_are_refused_before_reading(api):  # noqa: F811
    c, *_ = api
    r = c.post("/circulars", headers={**H("tok-analyst"), "Idempotency-Key": "big", "Content-Length": str(50_000_000)},
               content=b"{}")
    assert r.status_code == 413


def test_every_obligation_shows_its_outcome_and_exactly_one_is_the_drafted_rule(api):  # noqa: F811
    c, *_ = api
    submit(c)
    obs = c.get("/cases/case-1/obligations", headers=H("tok-approver")).json()["obligations"]
    assert obs and all(o["outcome"] and o["outcome_label"] and o["reason"] for o in obs)
    kinds = [o["outcome"] for o in obs]
    assert kinds.count("rule_drafted") == 1
    assert {"process_control"} & set(kinds)                      # the e-mandate circular has facility duties
    assert all(o["outcome"] in {"rule_drafted", "process_control", "not_automatable", "not_drafted", "covered"}
               for o in obs)


def test_the_console_html_is_never_cached_but_hashed_assets_are(tmp_path):
    """A cached index.html names a bundle a rebuild deleted: the page goes blank."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "assets" / "index-abc.js").write_text("1")
    from services.contracts.fakes.audit import InMemoryAuditLog
    from services.contracts.fakes.registry import InMemoryRegistry
    c = TestClient(create_app(users={}, port=None, registry=InMemoryRegistry(), audit=InMemoryAuditLog(),
                              upload_root=tmp_path, console_dir=tmp_path, gates=default_gates()))
    assert c.get("/").headers["cache-control"] == "no-store"
    assert "immutable" in c.get("/assets/index-abc.js").headers["cache-control"]


def test_me_returns_the_roles_that_count_in_this_session(api):  # noqa: F811
    c, *_ = api
    assert c.get("/me").status_code == 401
    r = c.get("/me", headers=H("tok-approver")).json()
    assert r["roles"] == ["approver"] and r["inactive_roles"] == [] and r["subject"]
    assert c.get("/me", headers=H("tok-analyst")).json()["roles"] == ["analyst"]
    assert c.get("/me", headers=H("tok-auditor")).json()["roles"] == ["auditor"]


def test_rule_source_returns_rule_clause_and_span_and_hides_text_from_an_auditor(api):  # noqa: F811
    c, *_ = api
    submit(c)
    assert c.get("/cases/case-1/rule").status_code == 401
    r = c.get("/cases/case-1/rule", headers=H("tok-approver")).json()
    assert r["rule"]["when"] and r["rule"]["rule_hash"].startswith("sha256:") and r["obligation_id"]
    assert r["clause"]["text"] and r["span"] and r["span"] in r["clause"]["text"]
    assert r["full"]["when"] == r["rule"]["when"] and "previous" in r        # full body for the side-by-side diff
    a = c.get("/cases/case-1/rule", headers=H("tok-auditor")).json()
    assert a["clause"]["text"] is None and a["span"] is None and a["rule"]["when"]
    assert c.get("/cases/case-1/rule", headers=H("tok-owner")).status_code == 403


def test_limits_endpoint_serves_the_grid_to_every_reader_role(api):  # noqa: F811
    c, *_ = api
    submit(c)
    assert c.get("/cases/case-1/limits").status_code == 401
    for tok in ("tok-approver", "tok-analyst", "tok-auditor"):
        g = c.get("/cases/case-1/limits", headers=H(tok)).json()
        assert "supported" in g
    assert c.get("/cases/case-1/limits", headers=H("tok-owner")).status_code == 403
