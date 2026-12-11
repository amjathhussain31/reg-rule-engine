from services.retrieval.embed import DIM, HashingEmbedder, cosine
from services.retrieval.evaluate import gold_docs, load_gold, recall_at_k
from services.retrieval.hybrid import Doc, InMemoryIndex, rrf


def test_embedding_is_deterministic_normalised_and_256_wide():
    e = HashingEmbedder()
    a, b = e.embed("Recurring debit notification"), e.embed("Recurring debit notification")
    assert a == b and len(a) == DIM and abs(cosine(a, a) - 1) < 1e-9
    assert cosine(a, e.embed("cash transaction report to FIU")) < cosine(a, e.embed("notification of recurring debits"))
    assert e.embed("") == [0.0] * DIM


def test_rrf_rewards_agreement_and_is_stable():
    fused = rrf(["a", "b", "c"], ["b", "a", "d"])
    assert [d for d, *_ in fused][:2] == ["a", "b"] and fused[0][1] == fused[1][1]
    assert [d for d, *_ in fused] == [d for d, *_ in rrf(["a", "b", "c"], ["b", "a", "d"])]


def test_index_is_append_only():
    ix = InMemoryIndex()
    ix.add(Doc("policy", "p1", "h", "text one"))
    ix.add(Doc("policy", "p1", "h", "text one"))
    import pytest
    with pytest.raises(ValueError):
        ix.add(Doc("policy", "p1", "h", "changed"))


def test_kinds_filter():
    ix = InMemoryIndex()
    for d in gold_docs(load_gold()):
        ix.add(d)
    assert all(h.kind == "rule" for h in ix.search("cash deposits", k=3, kinds=("rule",)))


def test_recall_at_k_on_the_gold_set():
    gold = load_gold()
    ix = InMemoryIndex()
    for d in gold_docs(gold):
        ix.add(d)
    r1, r3, r5 = (recall_at_k(ix, gold, k) for k in (1, 3, 5))
    print(f"in-memory hybrid recall@1={r1:.2f} @3={r3:.2f} @5={r5:.2f}")
    assert r5 >= 0.9 and r3 >= 0.8
