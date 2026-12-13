import json
from pathlib import Path

import pytest

from services.agents.applicability import ApplicabilityAgent, BankProfile
from services.ingestion.status import assess
from tests.agents_helpers import ScriptedClient, sample

GOLD = json.loads((Path(__file__).resolve().parents[2] / "data" / "gold" / "agents_v1.json").read_text())
PROFILES = {k: BankProfile(id=k, **v) for k, v in GOLD["profiles"].items()}


@pytest.mark.parametrize("c", GOLD["circulars"], ids=lambda c: c["id"])
@pytest.mark.parametrize("pid", list(PROFILES))
def test_gold_applicability_is_decided_by_rules_without_a_model_call(c, pid):
    r = sample(c["file"].split("/")[1], c["id"])
    client = ScriptedClient("must not be called")
    a = ApplicabilityAgent(client).run(r.circular, assess(r), PROFILES[pid])
    assert a.verdict == c["applicability"][pid] and a.decided_by == "rules" and client.calls == []
    assert a.status == c["status"]
    if c["status"] == "subsumed":
        assert a.parent_ref == c["parent_ref"] and "parent" in a.explanation


def test_undecidable_profile_goes_to_the_llm_and_bad_citations_become_ambiguous():
    r = sample("emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    odd = BankProfile(id="X", licence="payments_bank", products=["deposits"], roles=["issuer"])
    good = ScriptedClient({"verdict": "applies", "reasons": [{"clause_id": "RBI-EMANDATE-2026/2", "confidence": "0.8"}],
                           "explanation": "issuer"})
    a = ApplicabilityAgent(good).run(r.circular, assess(r), odd)
    assert a.verdict == "applies" and a.decided_by == "llm" and good.calls[0]["task"] == "applicability"
    bad = ScriptedClient({"verdict": "applies", "reasons": [{"clause_id": "made-up", "confidence": "1"}]})
    assert ApplicabilityAgent(bad).run(r.circular, assess(r), odd).verdict == "ambiguous"


def test_bank_profile_is_a_named_input_artefact_and_a_refusing_route_means_a_human_decides():
    from services.contracts import errors

    r = sample("emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    odd = BankProfile(id="X", licence="payments_bank", products=["deposits"], roles=["issuer"])
    good = ScriptedClient({"verdict": "ambiguous", "reasons": [], "explanation": "unclear"})
    ApplicabilityAgent(good).run(r.circular, assess(r), odd)
    assert good.calls[0]["artifacts"] == ["circular:RBI-EMANDATE-2026", "profile:X"]

    class Refusing:
        def chat(self, *a, **k):
            raise errors.PolicyViolation("no route may carry internal data")
    a = ApplicabilityAgent(Refusing()).run(r.circular, assess(r), odd)
    assert a.verdict == "ambiguous" and "human" in a.explanation
    weird = BankProfile(id="x y<>", licence="payments_bank", products=["deposits"], roles=["issuer"])
    assert ApplicabilityAgent(good).run(r.circular, assess(r), weird).verdict == "ambiguous"
    assert len(good.calls) == 1                                       # a bad profile id never reached the model
