"""Hybrid retrieval over policies and rules (P4.4): dense (embedding cosine) + sparse (full text), fused with
reciprocal rank fusion (RRF, k=60). Two implementations with the same interface:
- `InMemoryIndex`: BM25 + cosine in Python (tests, evaluation);
- `PgIndex`: pgvector `<=>` + Postgres `websearch_to_tsquery`/`ts_rank_cd` over `policy_chunk` and `rule_doc`.
Policy text is INTERNAL by default: callers decide where results may go (the gateway re-labels by artefact id).
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Protocol

from .embed import DIM, HashingEmbedder, cosine, tokens

RRF_K = 60


@dataclass(frozen=True)
class Doc:
    kind: str     # "policy" | "rule"
    doc_id: str   # policy chunk id, or rule hash
    ref: str      # policy hash, or rule id
    text: str


@dataclass(frozen=True)
class Hit:
    kind: str
    doc_id: str
    ref: str
    score: float
    dense_rank: int | None
    sparse_rank: int | None


class Index(Protocol):
    def add(self, doc: Doc) -> None: ...
    def search(self, query: str, k: int = 5, kinds: tuple[str, ...] = ("policy", "rule")) -> list[Hit]: ...


def rrf(dense: list[str], sparse: list[str]) -> list[tuple[str, float, int | None, int | None]]:
    scores: dict[str, float] = {}
    for ranks in (dense, sparse):
        for i, d in enumerate(ranks):
            scores[d] = scores.get(d, 0.0) + 1.0 / (RRF_K + i + 1)
    dpos = {d: i + 1 for i, d in enumerate(dense)}
    spos = {d: i + 1 for i, d in enumerate(sparse)}
    out = [(d, s, dpos.get(d), spos.get(d)) for d, s in scores.items()]
    return sorted(out, key=lambda t: (-t[1], t[0]))


@dataclass
class InMemoryIndex:
    embedder: HashingEmbedder = field(default_factory=HashingEmbedder)
    docs: dict[str, Doc] = field(default_factory=dict)
    vecs: dict[str, list[float]] = field(default_factory=dict)
    tf: dict[str, Counter] = field(default_factory=dict)

    def add(self, doc: Doc) -> None:
        if doc.doc_id in self.docs:
            if self.docs[doc.doc_id] != doc:
                raise ValueError(f"document {doc.doc_id} already indexed with other content (append-only)")
            return
        self.docs[doc.doc_id] = doc
        self.vecs[doc.doc_id] = self.embedder.embed(doc.text)
        self.tf[doc.doc_id] = Counter(tokens(doc.text))

    def _bm25(self, q: list[str], ids: list[str], k1: float = 1.2, b: float = 0.75) -> dict[str, float]:
        n = len(ids)
        avg = sum(sum(self.tf[i].values()) for i in ids) / max(n, 1)
        df = Counter(t for i in ids for t in set(self.tf[i]))
        out = {}
        for i in ids:
            tf, dl = self.tf[i], sum(self.tf[i].values())
            s = 0.0
            for t in set(q):
                if tf[t]:
                    idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                    s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * dl / max(avg, 1e-9)))
            if s > 0:
                out[i] = s
        return out

    def search(self, query: str, k: int = 5, kinds: tuple[str, ...] = ("policy", "rule")) -> list[Hit]:
        ids = [i for i, d in self.docs.items() if d.kind in kinds]
        qv = self.embedder.embed(query)
        dense = sorted(ids, key=lambda i: (-cosine(qv, self.vecs[i]), i))[: max(k * 4, 20)]
        dense = [i for i in dense if cosine(qv, self.vecs[i]) > 0]
        bm = self._bm25(tokens(query), ids)
        sparse = sorted(bm, key=lambda i: (-bm[i], i))[: max(k * 4, 20)]
        return [Hit(self.docs[d].kind, d, self.docs[d].ref, s, dr, sr) for d, s, dr, sr in rrf(dense, sparse)[:k]]


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/#()-]{0,199}$")


def chunk_id(policy_hash: str, clause_id: str) -> str:
    return "pc:" + hashlib.sha256(f"{policy_hash}|{clause_id}".encode()).hexdigest()[:32]


class PgIndex:
    """Over `policy_chunk` (policies) and `rule_doc` (rule versions). Uses the Registry's connection pool."""

    def __init__(self, pool, embedder: HashingEmbedder | None = None):
        self.pool, self.embedder = pool, embedder or HashingEmbedder()

    @staticmethod
    def _vec(v: list[float]) -> str:
        assert len(v) == DIM
        return "[" + ",".join(f"{x:.6f}" for x in v) + "]"

    def add_policy(self, policy_hash: str, title: str, clause_id: str, text: str, business_unit: str | None = None):
        if not _ID.match(clause_id) or not text.strip() or "\x00" in text + title:
            raise ValueError("bad policy chunk")
        cid = chunk_id(policy_hash, clause_id)
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO policy_doc (policy_hash, title, business_unit) VALUES (%s, %s, %s) "
                         "ON CONFLICT DO NOTHING", (policy_hash, title, business_unit))
            conn.execute("INSERT INTO policy_chunk (chunk_id, policy_hash, policy_clause_id, text, embedding) "
                         "VALUES (%s, %s, %s, %s, %s::vector) ON CONFLICT DO NOTHING",
                         (cid, policy_hash, clause_id, text, self._vec(self.embedder.embed(text))))
            # the gateway joins the label of every quoted hit (`policy:<chunk id>`): bank policy text is INTERNAL
            conn.execute("INSERT INTO artifact_label (artifact_id, label) VALUES (%s, 'INTERNAL') "
                         "ON CONFLICT (artifact_id) DO NOTHING", (f"policy:{cid}",))
        return cid

    def texts(self) -> dict[str, str]:
        """chunk id -> text of every policy chunk (what the mapper quotes to the model, once the gateway allows it)."""
        with self.pool.connection() as conn:
            return {r[0]: r[1] for r in conn.execute("SELECT chunk_id, text FROM policy_chunk").fetchall()}

    def add_rule(self, rule_hash: str, rule_id: str, text: str) -> None:
        if not text.strip() or "\x00" in text:
            raise ValueError("bad rule text")
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO rule_doc (rule_hash, rule_id, text, embedding) VALUES (%s, %s, %s, %s::vector) "
                         "ON CONFLICT DO NOTHING", (rule_hash, rule_id, text, self._vec(self.embedder.embed(text))))

    def search(self, query: str, k: int = 5, kinds: tuple[str, ...] = ("policy", "rule")) -> list[Hit]:
        if not 1 <= k <= 50:
            raise ValueError("k must be 1..50")
        n = max(k * 4, 20)
        qv = self._vec(self.embedder.embed(query))
        parts_d, parts_s, params_d, params_s = [], [], [], []
        if "policy" in kinds:
            parts_d.append("SELECT 'policy' AS kind, chunk_id AS id, policy_hash AS ref, embedding <=> %s::vector AS d "
                           "FROM policy_chunk WHERE embedding IS NOT NULL")
            params_d.append(qv)
            parts_s.append("SELECT 'policy' AS kind, chunk_id AS id, policy_hash AS ref, "
                           "ts_rank_cd(fts, websearch_to_tsquery('english', %s)) AS r FROM policy_chunk "
                           "WHERE fts @@ websearch_to_tsquery('english', %s)")
            params_s += [query, query]
        if "rule" in kinds:
            parts_d.append("SELECT 'rule', rule_hash, rule_id, embedding <=> %s::vector FROM rule_doc")
            params_d.append(qv)
            parts_s.append("SELECT 'rule', rule_hash, rule_id, ts_rank_cd(fts, websearch_to_tsquery('english', %s)) "
                           "FROM rule_doc WHERE fts @@ websearch_to_tsquery('english', %s)")
            params_s += [query, query]
        if not parts_d:
            return []
        with self.pool.connection() as conn:
            dense = conn.execute(" UNION ALL ".join(parts_d) + f" ORDER BY 4, 2 LIMIT {n}", params_d).fetchall()
            sparse = conn.execute(" UNION ALL ".join(parts_s) + f" ORDER BY 4 DESC, 2 LIMIT {n}", params_s).fetchall()
        meta = {r[1]: (r[0], r[2]) for r in dense + sparse}
        fused = rrf([r[1] for r in dense if r[3] < 1.0], [r[1] for r in sparse])
        return [Hit(meta[d][0], d, meta[d][1], s, dr, sr) for d, s, dr, sr in fused[:k]]
