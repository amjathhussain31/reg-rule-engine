"""P5.1: the agents gold set is consistent with the parsed samples (every span grounded, statuses as ingestion says)."""
import json
from pathlib import Path

import pytest

from services.ingestion.pdf import parse_pdf
from services.ingestion.status import assess
from services.registry.models import Obligation, check_grounding, span_hash

ROOT = Path(__file__).resolve().parents[2]
GOLD = json.loads((ROOT / "data" / "gold" / "agents_v1.json").read_text())


@pytest.mark.parametrize("c", GOLD["circulars"], ids=lambda c: c["id"])
def test_gold_spans_are_grounded_and_status_matches_ingestion(c):
    r = parse_pdf((ROOT / "samples" / c["file"]).read_bytes(), c["id"], c["id"])
    clauses = {s.clause.id: s.clause for s in r.spans}
    for i, g in enumerate(c["obligations"]):
        clause = clauses[f"{c['id']}/{g['clause']}"]
        ob = Obligation(id=f"OBL-G{i}", clause_id=clause.id, modality=g["modality"], actor=g["actor"], action="x",
                        span_text=g["span"], span_hash=span_hash(g["span"]), threshold=g.get("threshold"))
        check_grounding(ob, clause)
    a = assess(r)
    assert a.status.value == c["status"]
    if c["status"] != "live":
        assert all(v == "not_applies" for v in c["applicability"].values())
    if "parent_ref" in c:
        assert a.parent_ref == c["parent_ref"]


def test_gold_has_critical_obligations_and_a_rule_example():
    em = GOLD["circulars"][0]
    assert sum(o["critical"] for o in em["obligations"]) >= 8
    assert em["rules"] and em["rules"][0]["fires_on"] and em["rules"][0]["silent_on"]
