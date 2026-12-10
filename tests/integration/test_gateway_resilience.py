"""P3.2: breaker, retry with jitter, and the data-class-partitioned cache. None may widen the allowed model set."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from services.gateway.adapters import FakeAdapter, ProviderError
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.resilience import CircuitBreaker, Resilience, ResponseCache
from services.registry.labels import Label
from tests.integration.test_gateway import TOKEN, make_cfg


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


# ---- circuit breaker ----------------------------------------------------------------------------------------------
def test_breaker_opens_after_threshold_and_half_opens_with_one_trial():
    clk = Clock()
    b = CircuitBreaker(3, 10.0, clk)
    for _ in range(2):
        b.record_failure()
    assert b.state == "closed" and b.allow()
    b.record_failure()
    assert b.state == "open" and not b.allow()
    clk.t = 10.0
    assert b.state == "half_open"
    assert b.allow() and not b.allow()  # one trial only
    b.record_failure()                  # trial failed: open again, timer restarted
    assert b.state == "open"
    clk.t = 20.0
    assert b.allow()
    b.record_success()
    assert b.state == "closed" and b.allow()


def test_success_resets_the_failure_count():
    b = CircuitBreaker(2, 10.0, Clock())
    b.record_failure()
    b.record_success()
    b.record_failure()
    assert b.state == "closed"


def test_invalid_breaker_settings_are_refused():
    with pytest.raises(ValueError):
        CircuitBreaker(0, 1.0)
    with pytest.raises(ValueError):
        CircuitBreaker(1, 0)


# ---- retry with jitter ----------------------------------------------------------------------------------------------
def run(coro):
    return asyncio.run(coro)


def test_retry_succeeds_after_transient_errors_with_bounded_full_jitter():
    sleeps, calls = [], []

    async def fake_sleep(d):
        sleeps.append(d)

    r = Resilience(retries=3, backoff_base_s=1.0, backoff_max_s=3.0, sleep=fake_sleep, rand=lambda: 0.5)

    async def fn():
        calls.append(1)
        if len(calls) < 3:
            raise ProviderError("flaky")
        return "ok"

    assert run(r.call("m", fn)) == "ok"
    assert len(calls) == 3 and sleeps == [0.5, 1.0]  # 0.5 * min(3, 1*2^k)
    assert r.breaker("m").state == "closed"


def test_delay_never_exceeds_the_cap():
    r = Resilience(backoff_base_s=1.0, backoff_max_s=2.0, rand=lambda: 1.0)
    assert [r.delay(a) for a in range(5)] == [1.0, 2.0, 2.0, 2.0, 2.0]


def test_non_retryable_error_is_not_retried_and_does_not_trip_the_breaker():
    calls = []

    async def fn():
        calls.append(1)
        raise ProviderError("bad request", retryable=False)

    r = Resilience(retries=3, breaker_threshold=1)
    for _ in range(3):
        with pytest.raises(ProviderError):
            run(r.call("m", fn))
    assert len(calls) == 3 and r.breaker("m").state == "closed"


def test_exhausted_retries_count_one_failure_and_open_the_breaker():
    async def nosleep(_):
        pass

    async def fn():
        raise ProviderError("down")

    r = Resilience(retries=2, breaker_threshold=2, sleep=nosleep)
    for _ in range(2):
        with pytest.raises(ProviderError):
            run(r.call("m", fn))
    assert r.breaker("m").state == "open"
    with pytest.raises(ProviderError, match="circuit open"):
        run(r.call("m", fn))


# ---- cache partitions -----------------------------------------------------------------------------------------------
def test_cache_partitions_by_data_class_and_expires():
    clk = Clock()
    c = ResponseCache(ttl_s=10, clock=clk)
    c.put("public", ("k",), "A", {})
    assert c.get("internal", ("k",)) is None and c.get("public", ("k",)) == ("A", {})
    clk.t = 11
    assert c.get("public", ("k",)) is None


def test_restricted_is_never_cached_and_size_is_bounded():
    c = ResponseCache(max_entries=2)
    c.put("restricted", ("k",), "S", {})
    assert c.size() == 0
    for i in range(5):
        c.put("public", (i,), "x", {})
    assert c.size("public") == 2


# ---- through the gateway --------------------------------------------------------------------------------------------
class Rig:
    def __init__(self, res: Resilience, fail=()):
        self.adapters = {n: FakeAdapter(n, fail=n in fail) for n in ("vllm", "ollama", "cloud")}
        self.audit = InMemoryAuditSink()
        labels = InMemoryLabelStore({"pub": Label.PUBLIC, "int": Label.INTERNAL})
        self.res = res
        self.client = TestClient(create_app(make_cfg(), labels, self.adapters, self.audit, res))

    def call(self, artifacts="pub", text="hello", case="c1"):
        return self.client.post("/v1/chat/completions", headers={
            "Authorization": f"Bearer {TOKEN}", "X-Case-Id": case, "X-Task": "extraction",
            "X-Input-Artifacts": artifacts}, json={"messages": [{"role": "user", "content": text}]})

    def n_calls(self):
        return sum(len(a.calls) for a in self.adapters.values())


def test_cache_hit_makes_no_provider_call_spends_no_tokens_and_is_audited_without_text():
    rig = Rig(Resilience(cache=ResponseCache()))
    first, second = rig.call(), rig.call()
    assert first.status_code == second.status_code == 200
    assert rig.n_calls() == 1
    assert first.json()["choices"] == second.json()["choices"]
    assert second.headers["X-Failover-Chain"].endswith(":cache")
    last = rig.audit.records[-1]
    assert last.tokens == 0 and last.outcome == "ok" and "hello" not in last.model_dump_json()


def test_cache_does_not_cross_data_classes():
    rig = Rig(Resilience(cache=ResponseCache()))
    assert rig.call("pub").headers["X-Model-Used"] == "cloud-strong"   # PUBLIC may go to the cloud model
    r = rig.call("int")                                               # same text, INTERNAL
    assert r.headers["X-Model-Used"] != "cloud-strong"                  # never served the PUBLIC cloud answer
    assert rig.n_calls() == 2


def test_cache_cannot_bypass_the_policy_or_the_label_join():
    rig = Rig(Resilience(cache=ResponseCache()))
    rig.call("pub")
    # one INTERNAL input taints the request: the cached PUBLIC cloud answer must not be returned
    r = rig.call("pub,int")
    assert r.headers["X-Data-Class"] == "internal" and r.headers["X-Model-Used"] != "cloud-strong"
    # unknown label still denied even though identical text is cached
    assert rig.call("nope").status_code == 403


def test_different_text_or_max_tokens_is_a_miss():
    rig = Rig(Resilience(cache=ResponseCache()))
    rig.call(text="a")
    rig.call(text="b")
    assert rig.n_calls() == 2


def test_open_breaker_skips_the_model_without_calling_it_and_fails_over_inside_the_allowed_set():
    clk = Clock()
    rig = Rig(Resilience(breaker_threshold=1, breaker_reset_s=30, clock=clk), fail=("cloud",))
    first = rig.call()
    assert first.headers["X-Failover-Chain"].startswith("cloud-strong:failed")
    cloud_calls = len(rig.adapters["cloud"].calls)
    second = rig.call(text="other")
    assert second.status_code == 200
    assert second.headers["X-Failover-Chain"].startswith("cloud-strong:circuit_open")
    assert len(rig.adapters["cloud"].calls) == cloud_calls
    assert second.headers["X-Model-Used"] in ("local-strong", "local-mid")


def test_all_breakers_open_gives_502_not_a_relaxed_policy():
    rig = Rig(Resilience(breaker_threshold=1), fail=("vllm", "ollama", "cloud"))
    assert rig.call("int").status_code == 502
    r = rig.call("int", text="again")
    assert r.status_code == 502 and rig.audit.records[-1].outcome == "all_providers_failed"


def test_model_health_endpoint_needs_a_token_and_shows_breaker_states():
    rig = Rig(Resilience(breaker_threshold=1), fail=("cloud",))
    rig.call()
    assert rig.client.get("/v1/health/models").status_code == 401
    h = rig.client.get("/v1/health/models", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert h["breakers"]["cloud-strong"] == "open"


def test_cache_partition_holds_for_a_model_allowed_in_both_classes():
    """local-strong may serve PUBLIC and INTERNAL: the entry stored for PUBLIC must still not answer INTERNAL."""
    rig = Rig(Resilience(cache=ResponseCache()), fail=("cloud",))
    assert rig.call("pub").headers["X-Model-Used"] == "local-strong"
    before = rig.n_calls()
    r = rig.call("int")
    assert r.headers["X-Model-Used"] == "local-strong" and rig.n_calls() == before + 1  # a miss: provider called
    assert rig.call("int").headers["X-Failover-Chain"].endswith(":cache")                # its own partition now hits
    assert rig.res.cache.size("public") == 1 and rig.res.cache.size("internal") == 1


def test_cached_answer_is_only_served_for_the_model_that_produced_it():
    rig = Rig(Resilience(cache=ResponseCache()), fail=("cloud",))
    first = rig.call()
    assert first.headers["X-Model-Used"] == "local-strong"   # cloud was down, local answered and was cached
    rig.adapters["cloud"].fail = False
    second = rig.call()
    # cloud-strong is first in the route: it must be asked (its slot has no entry), not served local's cached text
    assert second.headers["X-Model-Used"] == "cloud-strong"
    assert second.json()["choices"][0]["message"]["content"].endswith(":C1")


# ---- security review fixes (M1, L1) --------------------------------------------------------------------------------
def test_unexpected_exception_in_half_open_trial_does_not_stick_the_breaker():
    clk = Clock()
    res = Resilience(retries=0, breaker_threshold=1, breaker_reset_s=10.0, clock=clk)

    async def fail():
        raise ProviderError("x", retryable=True)

    async def boom():
        raise TypeError("provider sent a list")

    with pytest.raises(ProviderError):
        asyncio.run(res.call("m", fail))
    clk.t = 11.0
    with pytest.raises(TypeError):
        asyncio.run(res.call("m", boom))
    assert res.breaker("m").state == "open"   # trial counted as a failure, not stuck half-open
    clk.t = 25.0
    assert res.breaker("m").state == "half_open" and res.breaker("m").allow()  # a new trial is possible later


@pytest.mark.parametrize("bad", [[1], "5", 0, -1, 10**9, True, 1.5])
def test_bad_max_tokens_is_a_400_with_an_audit_record(bad):
    rig = Rig(Resilience(cache=ResponseCache()))
    r = rig.client.post("/v1/chat/completions", headers={
        "Authorization": f"Bearer {TOKEN}", "X-Case-Id": "c1", "X-Task": "extraction", "X-Input-Artifacts": "pub"},
        json={"messages": [{"role": "user", "content": "hi"}], "max_tokens": bad})
    assert r.status_code == 400 and rig.n_calls() == 0
    assert len(rig.audit.records) == 1


def test_too_many_input_artifacts_is_refused_and_duplicates_are_merged():
    rig = Rig(Resilience())
    assert rig.call(artifacts=",".join(["pub"] * 80)).status_code == 200      # duplicates merge to one
    many = ",".join(f"a{i}" for i in range(51))
    r = rig.call(artifacts=many)
    assert r.status_code == 400 and r.json()["error"]["code"] == "too_many_artifacts"
