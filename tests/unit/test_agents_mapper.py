from services.agents.mapper import PolicyMapper
from services.registry.models import Obligation, span_hash
from services.retrieval.evaluate import gold_docs, load_gold
from services.retrieval.hybrid import InMemoryIndex
from tests.agents_helpers import ScriptedClient


def ob(span="An issuer shall send a pre-transaction notification to the customer, at least 24 hours prior to the "
            "actual charge / debit.", automatable="yes"):
    return Obligation(id="OBL-N1", clause_id="RBI-EMANDATE-2026/6(a)", modality="MUST", actor="issuer",
                      action="send_pre_transaction_notification", span_text=span, span_hash=span_hash(span),
                      automatable=automatable)


def rig(*answers):
    ix, texts = InMemoryIndex(), {}
    for d in gold_docs(load_gold()):
        ix.add(d)
        texts[d.doc_id] = d.text
    c = ScriptedClient(*answers)
    return PolicyMapper(c, ix, texts), c


def test_non_automatable_needs_no_model_call():
    m, c = rig("unused")
    r = m.run(ob(automatable="no"))
    assert r.verdict == "NON_AUTOMATABLE" and not r.backtestable and c.calls == []


def test_covered_cites_retrieved_policy_and_hashes_come_from_the_index():
    m, c = rig({"verdict": "COVERED", "cited": ["POL-NOTIFY/2.1"], "explanation": "advance alert 24h"})
    r = m.run(ob())
    assert r.verdict == "COVERED" and r.policy_clause_ids == ["POL-NOTIFY/2.1"] and len(r.policy_hashes) == 1
    assert "POL-NOTIFY/2.1" in c.calls[0]["messages"][1]["content"]   # the hit was retrieved and quoted
    assert r.id == m.run(ob()).id                                    # deterministic id


def test_citation_outside_the_hits_is_repaired_or_becomes_gap():
    m, c = rig({"verdict": "COVERED", "cited": ["POL-INVENTED/1"]}, {"verdict": "COVERED", "cited": ["POL-X/9"]},
               {"verdict": "COVERED", "cited": ["nope"]})
    r = m.run(ob())
    assert r.verdict == "GAP" and len(c.calls) == 3 and "human" in r.explanation
    m2, _ = rig({"verdict": "COVERED", "cited": ["POL-INVENTED/1"]}, {"verdict": "GAP", "cited": []})
    assert m2.run(ob()).verdict == "GAP"


def test_every_quoted_hit_is_a_named_input_artefact_so_the_gateway_sees_its_label():
    """P9.2 review B1: policy text in the prompt must be declared, or its label never reaches the routing decision."""
    m, c = rig({"verdict": "COVERED", "cited": ["POL-NOTIFY/2.1"], "explanation": "x"})
    m.run(ob())
    prompt, arts = c.calls[0]["messages"][1]["content"], c.calls[0]["artifacts"]
    quoted = {line[1:].split("]")[0] for line in prompt.splitlines() if line.startswith("[") and "] (" in line}
    assert quoted and all(any(a.endswith(":" + q) for a in arts) for q in quoted), (quoted, arts)
    assert arts[0].startswith("obligation:")


def test_no_retrieved_hits_is_a_gap_without_any_model_call():
    """Nothing retrieved means nothing to cite, so GAP is the only acceptable verdict: ask nobody."""
    c = ScriptedClient({"verdict": "COVERED", "cited": ["POL-INVENTED/1"], "explanation": "must never be asked"})
    r = PolicyMapper(c, InMemoryIndex(), {}).run(ob())
    assert r.verdict == "GAP" and r.policy_clause_ids == [] and c.calls == []


def test_a_gateway_refusal_of_internal_policy_text_gives_an_honest_gap_not_a_failed_case():
    """Real run 2026-12-16: Groq's models are public-only, the gateway answered 503 policy_unavailable, the mapper
    let it escape and the case failed. Now the case goes on and says the policies were not compared."""
    from services.contracts.errors import PolicyUnavailable

    class Refusing:
        def chat(self, *a, **k):
            raise PolicyUnavailable("gateway 503 policy_unavailable: no approved model is allowed for this data class")

    m, _ = rig()
    m.client = Refusing()
    out = m.run(ob())
    assert out.verdict == "GAP" and not out.policy_clause_ids and "not compared" in out.explanation
    assert m.refused is True
    m.client = ScriptedClient({"verdict": "COVERED", "cited": ["POL-NOTIFY/2.1"], "explanation": "ok"})
    assert m.run(ob()).verdict == "COVERED" and m.refused is False     # the flag is per run
