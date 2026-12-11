"""P3.5: OpenTelemetry metrics and traces on the gateway; no content in attributes."""
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from services.gateway.adapters import FakeAdapter
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.telemetry import ALLOWED_ATTRS, Telemetry
from services.registry.labels import Label
from tests.integration.test_gateway import TOKEN, make_cfg


def rig():
    tel = Telemetry()
    spans = InMemorySpanExporter()
    tel.tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
    adapters = {n: FakeAdapter(n, reply="SECRET-OUTPUT") for n in ("vllm", "ollama", "cloud")}
    labels = InMemoryLabelStore({"artefact-77a": Label.PUBLIC, "res": Label.RESTRICTED})
    client = TestClient(create_app(make_cfg(), labels, adapters, InMemoryAuditSink(), telemetry=tel))
    return client, tel, spans


def call(client, artifacts="artefact-77a", token=TOKEN, task="extraction"):
    return client.post("/v1/chat/completions", headers={
        "Authorization": f"Bearer {token}", "X-Case-Id": "case-77", "X-Task": task, "X-Input-Artifacts": artifacts},
        json={"messages": [{"role": "user", "content": "PROMPT-TEXT"}]})


def test_requests_tokens_latency_and_span_are_recorded_without_content():
    client, tel, spans = rig()
    assert call(client).status_code == 200
    assert call(client, artifacts="res").status_code == 403
    snap = tel.snapshot()
    req = {r["attributes"]["outcome"]: r["value"] for r in snap if r["name"] == "gateway.requests"}
    assert req == {"ok": 1, "denied": 1}
    assert any(r["name"] == "gateway.tokens" and r["value"] > 0 for r in snap)
    assert any(r["name"] == "gateway.latency" and r["count"] == 1 for r in snap)
    dumped = str(snap) + str([s.to_json() for s in spans.get_finished_spans()])
    for secret in ("PROMPT-TEXT", "SECRET-OUTPUT", "case-77", "artefact-77a", TOKEN):
        assert secret not in dumped
    assert len(spans.get_finished_spans()) == 2
    for r in snap:
        assert set(r["attributes"]) <= ALLOWED_ATTRS


def test_unknown_task_and_bad_token_do_not_become_attributes():
    client, tel, _ = rig()
    call(client, token="wrong", task="attacker-chosen-1")
    call(client, task="attacker-chosen-2")
    assert "attacker-chosen" not in str(tel.snapshot())


def test_metrics_endpoint_needs_a_token():
    client, _, _ = rig()
    call(client)
    assert client.get("/v1/metrics").status_code == 401
    r = client.get("/v1/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and any(m["name"] == "gateway.requests" for m in r.json()["metrics"])


def test_disallowed_attribute_is_refused():
    import pytest
    with pytest.raises(AssertionError):
        Telemetry._attrs(case_id="x")
