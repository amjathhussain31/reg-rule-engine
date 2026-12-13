"""P1.4: the gateway takes labels from the Registry (fake here; Postgres in tests/db/test_pg_gateway_labels.py)."""
from fastapi.testclient import TestClient

from services.gateway.adapters import FakeAdapter
from services.gateway.app import create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.label_store import RegistryLabelStore
from services.registry.labels import Label
from tests.integration.test_gateway import TOKEN, make_cfg


def _client(store):
    adapters = {n: FakeAdapter(n) for n in ("vllm", "ollama", "cloud")}
    audit = InMemoryAuditSink()
    c = TestClient(create_app(make_cfg(), store, adapters, audit))
    return c, adapters, audit


def _call(c, artifacts):
    return c.post("/v1/chat/completions",
                  headers={"Authorization": f"Bearer {TOKEN}", "X-Case-Id": "c1", "X-Task": "extraction",
                           "X-Input-Artifacts": artifacts},
                  json={"messages": [{"role": "user", "content": "hi"}]})


class _Reg:
    """Minimal stand-in: label_of answers from a dict, raises what a real registry raises."""
    def __init__(self, labels, boom=None):
        self.labels, self.boom = labels, boom

    def label_of(self, artifact_id):
        from services.contracts import errors
        if self.boom:
            raise self.boom
        if artifact_id not in self.labels:
            raise errors.NotFound(artifact_id)
        return self.labels[artifact_id]


def test_known_label_is_used_and_unknown_artifact_is_denied():
    c, adapters, _ = _client(RegistryLabelStore(_Reg({"pub": Label.PUBLIC, "res": Label.RESTRICTED})))
    assert _call(c, "pub").status_code == 200
    assert _call(c, "nope").status_code == 403
    assert _call(c, "pub,res").json()["error"]["code"] == "restricted_data"


def test_registry_failure_is_503_not_a_default_label_and_no_model_is_called():
    for boom in (RuntimeError("db down"), TimeoutError("slow"), OSError("refused")):
        c, adapters, audit = _client(RegistryLabelStore(_Reg({"pub": Label.PUBLIC}, boom=boom)))
        r = _call(c, "pub")
        assert r.status_code == 503 and r.json()["error"]["code"] == "label_store_unavailable"
        assert all(len(a.calls) == 0 for a in adapters.values())
        assert audit.records[-1].outcome == "label_store_unavailable"
        assert "db down" not in r.text and "slow" not in r.text  # the cause is never echoed


def test_a_label_raised_in_the_registry_is_seen_on_the_next_call():
    reg = _Reg({"x": Label.PUBLIC})
    c, adapters, _ = _client(RegistryLabelStore(reg))
    assert _call(c, "x").status_code == 200
    reg.labels["x"] = Label.RESTRICTED
    assert _call(c, "x").json()["error"]["code"] == "restricted_data"


def test_a_bank_profile_artefact_is_always_internal_and_needs_no_stored_row():
    from services.contracts.fakes.registry import InMemoryRegistry
    from services.gateway.label_store import RegistryLabelStore
    from services.registry.labels import Label
    store = RegistryLabelStore(InMemoryRegistry())
    assert store.get("profile:BANK-1") == Label.INTERNAL
    assert store.get("profile:") is None and store.get("profile:a b") is None and store.get("profile:../x") is None
