"""P3.4 live check: real calls to both tiers through the gateway. Skipped unless LLM_API_KEY is set.
Only PUBLIC data and a trivial prompt are sent; the key is read from the environment by the adapter and never printed.
"""
import hashlib
import os

import pytest
import yaml
from fastapi.testclient import TestClient

from services.gateway.adapters import OpenAICompatibleAdapter
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.client import HttpGatewayClient
from services.gateway.config import GatewayConfig
from services.registry.labels import Label

pytestmark = pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY not set (live test)")
TOKEN = "live-test-token"
CRITIC = "live-critic-token"
MSG = [{"role": "user", "content": "Reply with the single word: ok"}]


@pytest.fixture
def rig():
    raw = yaml.safe_load(open("policies/models/routes.yaml"))
    raw["agents"]["extractor"]["token_sha256"] = hashlib.sha256(TOKEN.encode()).hexdigest()
    raw["agents"]["critic"]["token_sha256"] = hashlib.sha256(CRITIC.encode()).hexdigest()
    cfg = GatewayConfig.model_validate(raw)
    p = cfg.providers["groq"]
    adapters = {"groq": OpenAICompatibleAdapter("groq", p.base_url, os.environ[p.api_key_env], timeout_s=60)}
    audit = InMemoryAuditSink()
    labels = InMemoryLabelStore({"pub": Label.PUBLIC, "int": Label.INTERNAL, "res": Label.RESTRICTED})
    # `with`: one event loop for all calls (the adapter keeps an async HTTP client that is bound to it)
    with TestClient(create_app(cfg, labels, adapters, audit)) as http:
        yield (HttpGatewayClient("http://gw", TOKEN, "live-case", client=http),
               HttpGatewayClient("http://gw", CRITIC, "live-case", client=http), audit)


def test_both_tiers_answer_for_public_data_and_are_audited_without_text(rig):
    client, _, audit = rig
    strong = client.chat("extraction", ["pub"], MSG)                      # route: cloud-strong
    fast = client.chat("impact_narrative", ["pub"], MSG)                  # route: cloud-fast
    assert strong.model_used == "cloud-strong" and fast.model_used == "cloud-fast"
    assert strong.content.strip() and fast.content.strip()
    ok = [r for r in audit.records if r.outcome == "ok"]
    assert {r.model_used for r in ok} == {"cloud-strong", "cloud-fast"}
    assert all(r.tokens and r.input_hash and r.output_hash for r in ok)
    dumped = "".join(r.model_dump_json() for r in audit.records)
    assert "single word" not in dumped and os.environ["LLM_API_KEY"] not in dumped


def test_critic_can_be_forced_onto_the_other_family(rig):
    _, critic, _ = rig
    r = critic.chat("extraction_critic", ["pub"], MSG, exclude_families=["openai-gpt-oss"])
    assert r.model_used == "cloud-fast"


def test_internal_and_restricted_data_never_reach_groq(rig):
    from services.contracts import errors
    client, _, audit = rig
    with pytest.raises(errors.PolicyUnavailable):   # no contracted private endpoint yet: fail closed, no call made
        client.chat("extraction", ["int"], MSG)
    with pytest.raises(errors.PolicyViolation):
        client.chat("extraction", ["res"], MSG)
    assert all(r.outcome != "ok" for r in audit.records)
