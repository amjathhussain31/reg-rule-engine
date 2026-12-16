"""Item 6 (2026-12-16): the gateway panels read the REAL gateway's counters, demo traffic is a separate job."""
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2] / "deploy/compose"


def test_prometheus_scrapes_the_real_gateway_and_the_scripted_one_as_separate_jobs():
    cfg = yaml.safe_load((ROOT / "prometheus/prometheus.yml").read_text())
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    assert jobs["gateway"]["static_configs"][0]["targets"] == ["gateway:8000"]
    assert jobs["gateway"]["static_configs"][0]["labels"] == {"traffic": "real"}
    assert jobs["gateway-scripted"]["static_configs"][0]["labels"] == {"traffic": "demo"}
    assert jobs["gateway"]["metrics_path"] == "/metrics"


def test_every_gateway_panel_filters_to_a_job_and_shows_zero_instead_of_no_data():
    d = json.loads((ROOT / "grafana/dashboards/regengine.json").read_text())
    exprs = [(p["title"], t["expr"]) for p in d["panels"] for t in p["targets"] if "gateway_" in t["expr"]
             and "circuit" not in t["expr"]]
    assert len(exprs) >= 7
    for title, e in exprs:
        assert 'job="gateway' in e, (title, e)                      # never mixes real and demo traffic
    for title, e in exprs:
        if "rate(" in e and "/" not in e:                          # a ratio is allowed to be empty, a count is not
            assert "or vector(0)" in e, (title, e)


def test_the_scripted_gateway_exports_its_own_counter():
    from fastapi.testclient import TestClient

    from tools import scripted_gateway as g
    c = TestClient(g.app)
    r = c.post("/v1/chat/completions", headers={"x-task": "policy_mapping"}, json={"messages": []})
    assert r.status_code == 200
    body = c.get("/metrics").text
    assert "gateway_requests_total{" in body and 'task="policy_mapping"' in body and 'model="scripted-demo"' in body
