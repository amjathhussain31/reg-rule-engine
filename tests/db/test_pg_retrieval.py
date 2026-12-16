"""P4.4 on real PostgreSQL + pgvector: hybrid retrieval over policy_chunk and rule_doc, recall@k on the gold set."""
import psycopg
import pytest

from services.contracts.models import CaseInfo
from services.registry.postgres import PostgresRegistry
from services.retrieval.evaluate import load_gold, policy_hash, recall_at_k
from services.retrieval.hybrid import PgIndex
from tests.db.test_pg_registry import seed


@pytest.fixture
def ix(db, pg_url, schema):
    r = PostgresRegistry(pg_url, schema=schema)
    r.put_case(CaseInfo(id="case-1", requested_by="requester", author="agent"))
    yield r, PgIndex(r._pool)
    r.close()


def load(index, gold):
    for p in gold["policies"]:
        index.add_policy(policy_hash(p["policy"]), p["policy"], p["clause"], p["text"])


def test_recall_at_k_on_the_gold_policies(ix):
    reg, index = ix
    gold = load_gold()
    gold = {**gold, "queries": [{**q, "expected": [e for e in q["expected"] if not e.startswith("rule:")]}
                                for q in gold["queries"]]}
    load(index, gold)
    names = {}
    for p in gold["policies"]:
        names[(policy_hash(p["policy"]), p["clause"])] = f"{p['policy']}/{p['clause']}"
    with reg._pool.connection() as c:
        by_chunk = {cid: names[(h, cl)] for cid, h, cl in
                    c.execute("SELECT chunk_id, policy_hash, policy_clause_id FROM policy_chunk").fetchall()}
    r3 = recall_at_k(index, gold, 3, key=lambda h: by_chunk.get(h.doc_id))
    r5 = recall_at_k(index, gold, 5, key=lambda h: by_chunk.get(h.doc_id))
    print(f"pgvector+fts hybrid recall@3={r3:.2f} @5={r5:.2f}")
    assert r5 >= 0.9 and r3 >= 0.8


def test_rule_versions_are_searchable_and_append_only(ix, db):
    reg, index = ix
    ref = seed(reg)
    index.add_rule(ref.rule_hash, ref.rule_id, "Alert on cash deposits of INR 10,00,000 or more in a day")
    index.add_rule(ref.rule_hash, ref.rule_id, "Alert on cash deposits of INR 10,00,000 or more in a day")  # idempotent
    hits = index.search("daily cash deposits ten lakh", k=3, kinds=("rule",))
    assert hits and hits[0].doc_id == ref.rule_hash and hits[0].ref == ref.rule_id
    with pytest.raises(psycopg.errors.RaiseException):
        db.execute("UPDATE rule_doc SET text = 'x'")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        index.add_rule("sha256:" + "0" * 64, "R", "orphan")


def test_bad_k_and_bad_chunks_are_refused(ix):
    _, index = ix
    with pytest.raises(ValueError):
        index.search("x", k=0)
    with pytest.raises(ValueError):
        index.add_policy(policy_hash("P"), "P", "bad id with spaces", "t")


def test_a_loaded_policy_chunk_has_an_internal_label_the_gateway_can_read(ix):
    """The mapper quotes `policy:<chunk id>` to the model: an unlabelled id is refused (403), so loading must label it."""
    from services.registry.labels import Label
    reg, index = ix
    text = "AFA is required above INR 15,000."
    cid = index.add_policy(policy_hash("SYN-1"), "SYNTHETIC EXAMPLE", "1.1", text)
    assert reg.label_of(f"policy:{cid}") == Label.INTERNAL
    assert index.texts()[cid].startswith("AFA is required")
    assert index.add_policy(policy_hash("SYN-1"), "SYNTHETIC EXAMPLE", "1.1", text) == cid
