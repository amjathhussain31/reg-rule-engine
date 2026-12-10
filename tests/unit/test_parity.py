"""P3.6 parity harness (against a fake client, and once through the real gateway app with fake adapters)."""
import json

import pytest

from services.contracts import errors
from services.contracts.models import ChatResult
from services.evaluation.parity import ParityCase, run_parity


class FakeClient:
    """Answers per family; records the exclusions it was given."""
    def __init__(self, answers, raise_for=()):
        self.answers, self.raise_for, self.calls = answers, set(raise_for), []

    def chat(self, task, input_artifacts, messages, exclude_families=()):
        fam = next(f for f in self.answers if f not in exclude_families)
        self.calls.append((task, tuple(input_artifacts), tuple(exclude_families)))
        if fam in self.raise_for:
            raise errors.PolicyUnavailable("no model")
        return ChatResult(content=self.answers[fam], model_used=f"{fam}-m", data_class="PUBLIC")


def case(cid, check):
    return ParityCase(cid, "extraction", ("pub",), ({"role": "user", "content": "SECRET PROMPT"},), check)


IS_JSON = lambda t: "k" in json.loads(t)  # noqa: E731


def test_each_case_runs_against_each_family_with_the_others_excluded():
    c = FakeClient({"fa": '{"k":1}', "fb": "not json"})
    rep = run_parity(c, [case("c1", IS_JSON)], ["fa", "fb"])
    assert [(o.family, o.verdict) for o in rep.outcomes] == [("fa", "pass"), ("fb", "fail")]
    assert c.calls[0][2] == ("fb",) and c.calls[1][2] == ("fa",)
    assert rep.disagreements() == ["c1"]
    assert rep.summary()["fa"]["pass_rate"] == 1.0 and rep.summary()["fb"]["pass_rate"] == 0.0


def test_contract_errors_are_recorded_not_raised_and_a_crashing_check_is_a_fail():
    c = FakeClient({"fa": "x", "fb": "y"}, raise_for=["fb"])
    rep = run_parity(c, [case("c1", lambda t: 1 / 0)], ["fa", "fb"])
    assert [(o.verdict, o.error) for o in rep.outcomes] == [("fail", None), ("error", "PolicyUnavailable")]


def test_report_has_hashes_never_text_and_hash_ignores_latency():
    ticks = iter(range(0, 1000, 7))
    c = FakeClient({"fa": "ANSWER TEXT", "fb": "ANSWER TEXT"})
    r1 = run_parity(c, [case("c1", lambda t: True)], ["fa", "fb"], clock=lambda: next(ticks))
    r2 = run_parity(c, [case("c1", lambda t: True)], ["fa", "fb"])
    assert "ANSWER TEXT" not in r1.to_json() + r1.to_markdown() and "SECRET PROMPT" not in r1.to_json()
    assert r1.content_hash() == r2.content_hash()
    r3 = run_parity(FakeClient({"fa": "OTHER", "fb": "ANSWER TEXT"}), [case("c1", lambda t: True)], ["fa", "fb"])
    assert r3.content_hash() != r1.content_hash()


def test_write_creates_json_and_markdown(tmp_path):
    rep = run_parity(FakeClient({"fa": "a", "fb": "b"}), [case("c1", lambda t: True)], ["fa", "fb"])
    j, m = rep.write(tmp_path / "out")
    assert json.loads(j.read_text())["families"] == ["fa", "fb"] and "pass rate" in m.read_text()


@pytest.mark.parametrize("families", [["only"], ["a", "a"], []])
def test_needs_two_distinct_families(families):
    with pytest.raises(ValueError):
        run_parity(FakeClient({"fa": "x"}), [], families)


def test_through_the_real_gateway_a_restricted_case_errors_for_every_family():
    from fastapi.testclient import TestClient

    from services.gateway.adapters import FakeAdapter
    from services.gateway.app import InMemoryLabelStore, create_app
    from services.gateway.audit import InMemoryAuditSink
    from services.gateway.client import HttpGatewayClient
    from services.registry.labels import Label
    from tests.integration.test_gateway import TOKEN, make_cfg

    adapters = {n: FakeAdapter(n) for n in ("vllm", "ollama", "cloud")}
    labels = InMemoryLabelStore({"pub": Label.PUBLIC, "res": Label.RESTRICTED})
    http = TestClient(create_app(make_cfg(), labels, adapters, InMemoryAuditSink()))
    client = HttpGatewayClient("http://gw", TOKEN, "case-1", client=http)
    cases = [ParityCase("ok", "extraction", ("pub",), ({"role": "user", "content": "q"},), lambda t: True),
             ParityCase("secret", "extraction", ("res",), ({"role": "user", "content": "q"},), lambda t: True)]
    rep = run_parity(client, cases, ["fa", "fc"])
    by = {(o.case_id, o.family): o for o in rep.outcomes}
    assert by[("ok", "fa")].verdict == by[("ok", "fc")].verdict == "pass"
    assert by[("secret", "fa")].error == by[("secret", "fc")].error == "PolicyViolation"
    assert by[("ok", "fa")].model_used.startswith("local") and by[("ok", "fc")].model_used.startswith("cloud")
