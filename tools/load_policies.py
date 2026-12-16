"""Load the SYNTHETIC example bank policies (or a bank's own file in the same format) into the retrieval index.

    DATABASE_URL=... python tools/load_policies.py [path/to/policies.json]

Idempotent (a chunk is stored once). Each chunk is registered as an INTERNAL artefact, so the gateway knows its label:
a public-only model is refused policy text (ADR 0001), a model on a private endpoint is not. The synthetic file says
`"synthetic": true` and every title starts with "SYNTHETIC EXAMPLE".
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from services.registry.postgres import PostgresRegistry
from services.retrieval.evaluate import policy_hash
from services.retrieval.hybrid import PgIndex

DEFAULT = Path(__file__).resolve().parents[1] / "data/policies/synthetic_bank_policies.json"


def load(index: PgIndex, doc: dict) -> int:
    n = 0
    for p in doc["policies"]:
        for c in p["clauses"]:
            index.add_policy(policy_hash(p["policy"]), p["title"], c["clause"], c["text"])
            n += 1
    return n


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    reg = PostgresRegistry(os.environ["DATABASE_URL"])
    try:
        n = load(PgIndex(reg._pool), json.loads(path.read_text()))
    finally:
        reg.close()
    print(f"{n} policy clauses loaded from {path.name}")


if __name__ == "__main__":
    main()
