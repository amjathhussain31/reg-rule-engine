import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from services.gateway.adapters import FakeAdapter, OpenAICompatibleAdapter, ProviderError
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.config import ConfigError, GatewayConfig
from services.registry.labels import Label

TOKEN = "extractor-secret"
CRITIC_TOKEN = "critic-secret"
sha = lambda t: hashlib.sha256(t.encode()).hexdigest()  # noqa: E731


def make_cfg(mode="hybrid", **model_overrides) -> GatewayConfig:
    models = {
        "local-strong": dict(provider="vllm", model_name="L1", family="fa", location="local", status="approved",
                             classes=["public", "internal"]),
        "local-mid": dict(provider="ollama", model_name="L2", family="fb", location="local", status="approved",
                          classes=["public", "internal"]),
        "cloud-strong": dict(provider="cloud", model_name="C1", family="fc", location="cloud", status="approved",
                             classes=["public"]),
        "cloud-private": dict(provider="cloud", model_name="C2", family="fc", location="cloud", status="approved",
                              classes=["public", "internal"], private_endpoint=True),
    }
    for k, v in model_overrides.items():
        models[k].update(v)
    return GatewayConfig.model_validate({
        "providers": {"vllm": {"kind": "fake"}, "ollama": {"kind": "fake"}, "cloud": {"kind": "fake"}},
        "models": models,
        "routes": {
            "extraction": {"candidates": ["cloud-strong", "local-strong", "local-mid"]},
            "mapping": {"candidates": ["cloud-private", "local-strong", "local-mid"]},
            "critic": {"candidates": ["local-strong", "local-mid", "cloud-strong"]},
        },
        "agents": {"extractor": {"token_sha256": sha(TOKEN), "tasks": ["extraction", "mapping"]},
                   "critic": {"token_sha256": sha(CRITIC_TOKEN), "tasks": ["critic"]}},
        "global": {"deployment_mode": mode, "temperature": 0, "max_tokens_per_case": 100},
    })


class Env:
    def __init__(self, mode="hybrid", fail=(), **mo):
        self.cfg = make_cfg(mode, **mo)
        self.adapters = {n: FakeAdapter(n, fail=n in fail) for n in ("vllm", "ollama", "cloud")}
        self.audit = InMemoryAuditSink()
        self.labels = InMemoryLabelStore({"pub": Label.PUBLIC, "int": Label.INTERNAL, "res": Label.RESTRICTED})
        self.client = TestClient(create_app(self.cfg, self.labels, self.adapters, self.audit))

    def call(self, task="extraction", artifacts="pub", token=TOKEN, case="case-1", extra=None, body=None):
        headers = {"Authorization": f"Bearer {token}", "X-Case-Id": case, "X-Task": task}
        if artifacts is not None:
            headers["X-Input-Artifacts"] = artifacts
        headers.update(extra or {})
        return self.client.post("/v1/chat/completions", headers=headers,
                                json=body or {"messages": [{"role": "user", "content": "SECRET PROMPT TEXT"}]})

    def calls(self, name):
        return len(self.adapters[name].calls)


def test_public_data_uses_first_allowed_candidate_and_audit_has_no_text():
    e = Env()
    r = e.call()
    assert r.status_code == 200 and r.headers["X-Model-Used"] == "cloud-strong"
    rec = e.audit.records[-1]
    assert rec.outcome == "ok" and rec.data_class == "public" and rec.input_hash.startswith("sha256:")
    dumped = json.dumps(rec.model_dump())
    assert "SECRET PROMPT TEXT" not in dumped and r.json()["choices"][0]["message"]["content"] not in dumped


def test_internal_data_never_reaches_a_cloud_model_in_hybrid_mode():
    e = Env()
    r = e.call(artifacts="int")
    assert r.status_code == 200 and r.headers["X-Model-Used"] == "local-strong"
    assert e.calls("cloud") == 0


def test_label_join_one_internal_input_taints_the_request():
    e = Env()
    r = e.call(artifacts="pub,int")
    assert r.headers["X-Data-Class"] == "internal" and e.calls("cloud") == 0


def test_internal_data_may_use_a_contracted_private_endpoint_only_in_that_mode():
    e = Env(mode="private_endpoint")
    r = e.call(task="mapping", artifacts="int")
    assert r.headers["X-Model-Used"] == "cloud-private" and e.calls("cloud") == 1
    e2 = Env(mode="hybrid")
    r2 = e2.call(task="mapping", artifacts="int")
    assert r2.headers["X-Model-Used"] == "local-strong" and e2.calls("cloud") == 0


def test_local_only_mode_excludes_cloud_even_for_public_data():
    e = Env(mode="local_only")
    r = e.call()
    assert r.headers["X-Model-Used"] == "local-strong" and e.calls("cloud") == 0


def test_restricted_data_is_denied_and_no_adapter_is_called():
    e = Env()
    r = e.call(artifacts="pub,res")
    assert r.status_code == 403 and r.json()["error"]["code"] == "restricted_data"
    assert sum(e.calls(n) for n in e.adapters) == 0
    assert e.audit.records[-1].outcome == "denied"


def test_unlabelled_or_missing_inputs_fail_closed():
    e = Env()
    assert e.call(artifacts="unknown").status_code == 403
    assert e.call(artifacts="pub,unknown").status_code == 403
    assert e.call(artifacts=None).status_code == 403
    assert sum(e.calls(n) for n in e.adapters) == 0


def test_failover_stays_inside_the_allowed_set():
    e = Env(fail=("vllm",))
    r = e.call(artifacts="int")
    assert r.status_code == 200 and r.headers["X-Model-Used"] == "local-mid"
    assert r.headers["X-Failover-Chain"] == "local-strong:failed,local-mid:ok"
    e2 = Env(fail=("vllm", "ollama"))  # all local providers down, cloud healthy
    r2 = e2.call(artifacts="int")
    assert r2.status_code == 502 and r2.json()["error"]["code"] == "all_providers_failed"
    assert e2.calls("cloud") == 0, "internal data must not fail over to cloud"
    r3 = e2.call(artifacts="pub")  # public data may use the healthy cloud model
    assert r3.status_code == 200 and r3.headers["X-Model-Used"] == "cloud-strong"


def test_no_eligible_model_returns_policy_unavailable_not_a_relaxed_policy():
    e = Env(mode="hybrid", **{"local-strong": {"status": "candidate"}, "local-mid": {"status": "retired"}})
    r = e.call(artifacts="int")
    assert r.status_code == 503 and r.json()["error"]["code"] == "policy_unavailable"
    assert sum(e.calls(n) for n in e.adapters) == 0


def test_unapproved_models_are_never_used():
    e = Env(**{"cloud-strong": {"status": "candidate"}})
    assert e.call().headers["X-Model-Used"] == "local-strong"


def test_critic_family_exclusion():
    e = Env()
    assert e.call(task="critic", token=CRITIC_TOKEN).headers["X-Model-Used"] == "local-strong"
    r = e.call(task="critic", token=CRITIC_TOKEN, extra={"X-Exclude-Families": "fa"})
    assert r.headers["X-Model-Used"] == "local-mid"


def test_authentication_and_task_authorisation():
    e = Env()
    assert e.call(token="wrong").status_code == 401
    assert e.client.post("/v1/chat/completions", json={"messages": []}).status_code == 401
    assert e.call(task="critic").status_code == 403  # extractor token may not run the critic task
    assert e.call(task="nonexistent").status_code in (403, 404)
    assert sum(e.calls(n) for n in e.adapters) == 0


def test_temperature_is_pinned_by_the_gateway():
    e = Env()
    e.call(body={"messages": [{"role": "user", "content": "x"}], "temperature": 1.5})
    assert e.adapters["cloud"].calls[0]["temperature"] == 0


def test_per_case_token_budget():
    e = Env()
    for _ in range(10):  # 10 tokens per call, budget 100
        assert e.call().status_code == 200
    r = e.call()
    assert r.status_code == 429 and e.audit.records[-1].outcome == "budget_exceeded"
    assert e.call(case="case-2").status_code == 200  # other cases unaffected


def test_bad_body():
    e = Env()
    assert e.call(body={"messages": []}).status_code == 400


# ---- config validation -------------------------------------------------------------------
def test_config_rejects_cloud_model_serving_internal_without_private_endpoint():
    with pytest.raises(ValidationError, match="private endpoint"):
        make_cfg(**{"cloud-strong": {"classes": ["public", "internal"]}})


def test_config_rejects_unknown_references_and_restricted_class():
    cfg = make_cfg().model_dump(by_alias=True)
    cfg["routes"]["extraction"]["candidates"].append("ghost")
    with pytest.raises(ValidationError, match="unknown model"):
        GatewayConfig.model_validate(cfg)
    cfg = make_cfg().model_dump(by_alias=True)
    cfg["models"]["local-mid"]["classes"] = ["restricted"]
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate(cfg)
    assert ConfigError  # exported for callers


# ---- OpenAI-compatible adapter ------------------------------------------------------------
async def test_openai_adapter_request_shape_and_parsing():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}], "usage": {"total_tokens": 7}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    a = OpenAICompatibleAdapter("p", "http://x:8000/", api_key="k", client=client)
    res = await a.complete("m1", [{"role": "user", "content": "hi"}], 0.0, 50)
    assert res.content == "hello" and res.usage == {"total_tokens": 7}
    assert seen["url"] == "http://x:8000/v1/chat/completions" and seen["auth"] == "Bearer k"
    assert seen["body"] == {"model": "m1", "messages": [{"role": "user", "content": "hi"}],
                            "temperature": 0.0, "max_tokens": 50}


@pytest.mark.parametrize("status, retryable", [(500, True), (503, True), (429, True), (400, False), (404, False)])
async def test_openai_adapter_error_mapping(status, retryable):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, json={})))
    a = OpenAICompatibleAdapter("p", "http://x", client=client)
    with pytest.raises(ProviderError) as ei:
        await a.complete("m", [{"role": "user", "content": "x"}], 0.0, None)
    assert ei.value.retryable is retryable


async def test_openai_adapter_malformed_and_transport_errors():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"nope": 1})))
    with pytest.raises(ProviderError):
        await OpenAICompatibleAdapter("p", "http://x", client=client).complete("m", [{}], 0.0, None)

    def boom(request):
        raise httpx.ConnectError("down")

    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    with pytest.raises(ProviderError):
        await OpenAICompatibleAdapter("p", "http://x", client=client).complete("m", [{}], 0.0, None)
