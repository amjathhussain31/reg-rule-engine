"""Item 5: Prometheus text from the gateway and the platform exporter; no ids, no text, no tokens."""
import re

from services.observability.exporter import Collector, create_app
from services.observability.prom import render, sample
from tests.integration.test_gateway import TOKEN
from tests.integration.test_gateway_telemetry import call, rig

LINE = re.compile(r'^(#.*|[a-zA-Z_:][a-zA-Z0-9_:]*(\{([a-zA-Z_][a-zA-Z0-9_]*="[^"\\]*"(,|(?=\})))*\})? -?[0-9.e+-]+)$')


def test_gateway_metrics_are_valid_prometheus_text_with_the_names_the_alerts_use():
    client, *_ = rig()
    assert call(client).status_code == 200
    assert call(client, artifacts="res").status_code == 403
    r = client.get("/metrics")                        # no token on purpose: Prometheus holds no credential
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    lines = r.text.strip().splitlines()
    assert all(LINE.match(x) for x in lines), [x for x in lines if not LINE.match(x)]
    assert 'gateway_requests_total{data_class="public",model=' in r.text and 'outcome="ok"' in r.text
    assert 'outcome="denied"' in r.text
    assert "gateway_tokens_total" in r.text and "gateway_latency_ms_count" in r.text
    for secret in ("PROMPT-TEXT", "SECRET-OUTPUT", "case-77", "artefact-77a", TOKEN):
        assert secret not in r.text


def test_label_values_are_escaped():
    assert sample("m", 1, {"a": 'x"y\\z\nw'}) == 'm{a="x\\"y\\\\z w"} 1'
    assert render([("m", "gauge", "h", [({}, 2)])]) == "# HELP m h\n# TYPE m gauge\nm 2\n"


def test_every_metric_in_the_alert_rules_is_one_the_services_can_emit():
    from pathlib import Path

    import yaml
    root = Path(__file__).resolve().parents[2]
    rules = yaml.safe_load((root / "deploy/compose/prometheus/alerts.yml").read_text())["groups"]
    exprs = " ".join(r["expr"] for g in rules for r in g["rules"])
    used = set(re.findall(r"\b((?:regengine|gateway)_[a-z_]+)", exprs))
    sources = ("services/observability/exporter.py", "services/gateway/app.py", "services/observability/prom.py")
    emitted = "".join((root / f).read_text() for f in sources)
    for m in used:
        base = m.removesuffix("_total").removesuffix("_ms_count").removesuffix("_ms_sum")
        assert base in emitted or m in emitted, f"alert uses {m}, nothing emits it"


class Broken(Collector):
    def __init__(self):
        self.errors = 0

    def chain(self):
        raise RuntimeError("postgresql://user:SECRET@db/x is down")


def test_exporter_reports_failure_as_a_metric_not_as_a_made_up_zero_and_never_echoes_the_cause():
    from fastapi.testclient import TestClient
    text = TestClient(create_app(Broken())).get("/metrics").text
    assert "regengine_exporter_up 0" in text and "regengine_exporter_scrape_errors_total 1" in text
    assert "SECRET" not in text and "regengine_audit_chain_verified" not in text
