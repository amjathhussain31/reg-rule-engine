"""P1.4 against real Postgres: derived labels reach the gateway; raising a parent label cascades to the gateway."""
from fastapi.testclient import TestClient

from services.contracts.contract_tests.icd1 import CIRCULAR_ID, make_circular
from services.gateway.adapters import FakeAdapter
from services.gateway.app import create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.label_store import RegistryLabelStore
from services.registry.labels import Label
from services.registry.postgres import PostgresRegistry
from tests.integration.test_gateway import TOKEN, make_cfg


def _call(c, artifacts):
    return c.post("/v1/chat/completions",
                  headers={"Authorization": f"Bearer {TOKEN}", "X-Case-Id": "c1", "X-Task": "extraction",
                           "X-Input-Artifacts": artifacts},
                  json={"messages": [{"role": "user", "content": "hi"}]})


def test_gateway_reads_labels_from_postgres_and_follows_a_raise(db, pg_url, schema):
    reg = PostgresRegistry(pg_url, schema=schema)
    try:
        reg.put_circular(make_circular())
        reg.set_label(f"circular:{CIRCULAR_ID}", Label.INTERNAL)
        adapters = {n: FakeAdapter(n) for n in ("vllm", "ollama", "cloud")}
        audit = InMemoryAuditSink()
        c = TestClient(create_app(make_cfg(), RegistryLabelStore(reg), adapters, audit))
        assert _call(c, f"circular:{CIRCULAR_ID}").status_code == 200
        assert audit.records[-1].data_class == "internal"
        assert _call(c, "never-stored").status_code == 403
        reg.set_label(f"circular:{CIRCULAR_ID}", Label.RESTRICTED)
        r = _call(c, f"circular:{CIRCULAR_ID}")
        assert r.status_code == 403 and r.json()["error"]["code"] == "restricted_data"
    finally:
        reg.close()


def test_closed_registry_makes_the_gateway_fail_closed(db, pg_url, schema):
    reg = PostgresRegistry(pg_url, schema=schema)
    reg.put_circular(make_circular())
    adapters = {n: FakeAdapter(n) for n in ("vllm", "ollama", "cloud")}
    c = TestClient(create_app(make_cfg(), RegistryLabelStore(reg), adapters, InMemoryAuditSink()))
    reg.close()
    r = _call(c, f"circular:{CIRCULAR_ID}")
    assert r.status_code == 503
    assert all(len(a.calls) == 0 for a in adapters.values())
