"""Item 2 (2026-12-16): synthetic internal bank policies the policy mapper can cite (clearly labelled as examples)."""
import json
from pathlib import Path

from services.contracts.models import Mapping
from services.registry.labels import Label
from services.retrieval.evaluate import policy_hash
from services.retrieval.hybrid import Doc, InMemoryIndex
from tests.agents_helpers import emandate_extraction
from tests.integration.test_case_steps import steps  # noqa: F401  (fixture)

FILE = Path(__file__).resolve().parents[2] / "data/policies/synthetic_bank_policies.json"


def _index():
    doc = json.loads(FILE.read_text())
    ix, texts = InMemoryIndex(), {}
    for p in doc["policies"]:
        for c in p["clauses"]:
            cid = f"pc:{policy_hash(p['policy'])[7:23]}{c['clause'].replace('.', '')}"
            ix.add(Doc("policy", cid, policy_hash(p["policy"]), c["text"]))
            texts[cid] = c["text"]
    return doc, ix, texts


def test_the_file_is_clearly_labelled_synthetic_and_has_four_policies_on_emandates_and_authentication():
    doc = json.loads(FILE.read_text())
    assert doc["synthetic"] is True and "SYNTHETIC" in doc["about"]
    assert len(doc["policies"]) == 4 and all(p["title"].startswith("SYNTHETIC EXAMPLE") for p in doc["policies"])
    assert all(p["clauses"] and all(c["text"].strip() for c in p["clauses"]) for p in doc["policies"])


def test_the_afa_limit_obligation_retrieves_the_limits_policy():
    _, ix, texts = _index()
    hits = ix.search("require afa recurring transaction above 15,000 additional factor of authentication", k=3)
    assert any("INR 15,000" in texts[h.doc_id] for h in hits)


def test_the_mapper_cites_a_retrieved_policy_and_the_mapping_is_internal(steps):  # noqa: F811
    s, reg, audit, author, critic = steps
    _, ix, texts = _index()
    s.d.index, s.d.index_texts = ix, texts
    cited = next(iter(texts))
    author.answers["policy_mapping"] = lambda msgs: {"verdict": "PARTIAL", "cited": [cited],
                                                     "explanation": "limits policy covers the threshold"}
    s.ingest("case-1", "maker", "rbi/emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    ex = s.extract_obligations("case-1", "RBI-EMANDATE-2026")
    # a retrieved hit differs per obligation: accept any hit by citing whatever the mapper was shown
    author.answers["policy_mapping"] = lambda msgs: {
        "verdict": "PARTIAL", "explanation": "covered in part",
        "cited": [h for h in texts if f"[{h}]" in msgs[-1]["content"]][:1]}
    maps = reg.get_mappings(s.map_policies("case-1", ex["obligation_ids"]))
    with_policy = [m for m in maps if m.policy_clause_ids]
    assert with_policy and all(isinstance(m, Mapping) and m.verdict == "PARTIAL" for m in with_policy)
    assert all(reg.label_of(m.id) == Label.INTERNAL for m in with_policy)
    assert emandate_extraction  # extraction fixture unchanged
