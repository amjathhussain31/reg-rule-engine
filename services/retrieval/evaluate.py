"""recall@k of a retriever on a gold set (P4.4 gate: "retrieval recall@k measured")."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .hybrid import Doc, Index

GOLD = Path(__file__).resolve().parents[2] / "data" / "gold" / "retrieval_v1.json"


def policy_hash(policy: str) -> str:
    return "sha256:" + hashlib.sha256(policy.encode()).hexdigest()


def gold_docs(gold: dict) -> list[Doc]:
    docs = [Doc("policy", f"{p['policy']}/{p['clause']}", policy_hash(p["policy"]), p["text"])
            for p in gold["policies"]]
    docs += [Doc("rule", f"rule:{r['rule']}", r["rule"], r["text"]) for r in gold["rules"]]
    return docs


def recall_at_k(index: Index, gold: dict, k: int, key=lambda h: h.doc_id) -> float:
    found = total = 0
    for q in gold["queries"]:
        got = {key(h) for h in index.search(q["q"], k=k)}
        total += len(q["expected"])
        found += sum(1 for e in q["expected"] if e in got)
    return found / total


def load_gold() -> dict:
    return json.loads(GOLD.read_text())
