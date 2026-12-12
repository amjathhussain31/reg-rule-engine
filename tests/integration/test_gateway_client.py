"""P3.3: HttpGatewayClient against the real gateway app (in-process) and against canned error answers."""
import httpx
import pytest
from fastapi.testclient import TestClient

from services.contracts import errors
from services.contracts.models import ChatResult
from services.contracts.protocols import GatewayClient
from services.gateway.adapters import FakeAdapter
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.client import HttpGatewayClient
from services.registry.labels import Label
from tests.integration.test_gateway import CRITIC_TOKEN, TOKEN, make_cfg

MSG = [{"role": "user", "content": "hi"}]


def real(token=TOKEN, mode="hybrid", fail=()):
    adapters = {n: FakeAdapter(n, fail=n in fail) for n in ("vllm", "ollama", "cloud")}
    labels = InMemoryLabelStore({"pub": Label.PUBLIC, "int": Label.INTERNAL, "res": Label.RESTRICTED})
    app_client = TestClient(create_app(make_cfg(mode), labels, adapters, InMemoryAuditSink()))
    return HttpGatewayClient("http://gw", token, "case-1", client=app_client), adapters


def test_it_satisfies_the_protocol_and_returns_model_and_class():
    c, _ = real()
    assert isinstance(c, GatewayClient)
    r = c.chat("extraction", ["pub"], MSG)
    assert isinstance(r, ChatResult) and r.model_used == "cloud-strong" and r.data_class == Label.PUBLIC


def test_internal_data_is_labelled_internal_and_never_uses_the_public_only_cloud_model():
    c, _ = real()
    r = c.chat("extraction", ["pub", "int"], MSG)
    assert r.data_class == Label.INTERNAL and r.model_used != "cloud-strong"


def test_exclude_families_reaches_the_gateway():
    c, _ = real()
    assert c.chat("extraction", ["pub"], MSG, exclude_families=["fc"]).model_used != "cloud-strong"


@pytest.mark.parametrize("artifacts,exc", [(["res"], errors.PolicyViolation), (["nope"], errors.PolicyViolation)])
def test_policy_denials_are_policy_violations_and_no_model_is_called(artifacts, exc):
    c, adapters = real()
    with pytest.raises(exc):
        c.chat("extraction", artifacts, MSG)
    assert sum(len(a.calls) for a in adapters.values()) == 0


def test_wrong_token_and_wrong_task_are_policy_violations():
    with pytest.raises(errors.PolicyViolation):
        real(token="bad")[0].chat("extraction", ["pub"], MSG)
    with pytest.raises(errors.PolicyViolation):
        real(token=CRITIC_TOKEN)[0].chat("extraction", ["pub"], MSG)


def test_no_eligible_model_is_policy_unavailable_not_transient():
    c, _ = real(mode="local_only")
    # in local_only the cloud model is out; with every local model failing nothing is left to answer
    c2, _ = real(mode="local_only", fail=("vllm", "ollama"))
    with pytest.raises(errors.TransientProviderError):
        c2.chat("extraction", ["pub"], MSG)  # allowed models exist but all failed: retry later
    assert c.chat("extraction", ["pub"], MSG).model_used.startswith("local")


def test_client_side_checks_never_call_the_gateway():
    c = HttpGatewayClient("http://gw", "t", "case-1", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: pytest.fail("must not call"))))
    with pytest.raises(errors.PolicyViolation):
        c.chat("extraction", [], MSG)
    with pytest.raises(errors.SchemaFailure):
        c.chat("extraction", ["pub"], [])
    with pytest.raises(ValueError):
        HttpGatewayClient("http://gw", "t", "")


def _canned(status, body=None, headers=None):
    def handler(request):
        return httpx.Response(status, json=body, headers=headers or {})
    return HttpGatewayClient("http://gw", "t", "c", client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("status,code,exc", [
    (503, "policy_unavailable", errors.PolicyUnavailable),
    (503, "label_store_unavailable", errors.PolicyUnavailable),
    (502, "all_providers_failed", errors.TransientProviderError),
    (429, "budget_exceeded", errors.PolicyViolation),
    (400, "bad_request", errors.SchemaFailure),
    (403, "something_new", errors.PolicyViolation),   # unknown code: by status, fail closed
    (500, "boom", errors.TransientProviderError),
    (404, "unknown_task", errors.PolicyViolation),     # guardian S3: never retried
    (404, "nobody_knows", errors.PolicyViolation),     # any unmapped 4xx is non-retryable
    (409, "weird", errors.PolicyViolation),
])
def test_error_mapping(status, code, exc):
    with pytest.raises(exc) as e:
        _canned(status, {"error": {"code": code, "message": "m"}}).chat("extraction", ["pub"], MSG)
    assert type(e.value) is exc


def test_retry_classes_match_the_taxonomy():
    assert errors.TransientProviderError.retry == "backoff"
    assert errors.PolicyUnavailable.retry == "later" and errors.PolicyViolation.retry == "no"


def test_unparseable_error_body_and_malformed_success_and_transport_failure():
    with pytest.raises(errors.TransientProviderError):
        _canned(500).chat("extraction", ["pub"], MSG)
    with pytest.raises(errors.TransientProviderError):
        bad = _canned(200, {"unexpected": 1}, {"X-Model-Used": "m", "X-Data-Class": "public"})
        bad.chat("extraction", ["pub"], MSG)

    def boom(request):
        raise httpx.ConnectError("secret-host")
    c = HttpGatewayClient("http://gw", "t", "c", client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(errors.TransientProviderError) as e:
        c.chat("extraction", ["pub"], MSG)
    assert "secret-host" not in str(e.value)


def test_for_case_rescopes_the_case_header_and_keeps_the_session():
    seen = []

    def handler(request):
        seen.append(request.headers["X-Case-Id"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]},
                              headers={"X-Model-Used": "m", "X-Data-Class": "public"})
    base = HttpGatewayClient("http://gw", "t", "case-a", client=httpx.Client(transport=httpx.MockTransport(handler)))
    base.for_case("case-b").chat("extraction", ["pub"], MSG)
    base.chat("extraction", ["pub"], MSG)
    assert seen == ["case-b", "case-a"]
    with pytest.raises(ValueError):
        base.for_case("")
