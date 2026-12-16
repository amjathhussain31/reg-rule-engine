"""Item 4 (2026-12-16): the evidence pack ranks risks in words and keeps open questions as readable text."""
from tests.integration.test_case_steps import steps  # noqa: F401  (fixture)


def _pack(steps):  # noqa: F811
    s, reg, audit, author, critic = steps
    ing = s.ingest("case-1", "maker", "rbi/emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    ex = s.extract_obligations("case-1", "RBI-EMANDATE-2026")
    ref = s.author_rule("case-1", s.map_policies("case-1", ex["obligation_ids"]), ing["draftable"])
    bt = s.run_backtest("case-1", ref)
    pk = s.build_evidence_pack("case-1", ref, bt["impact_id"], {"medium": 1, "low": 2}, ["Clause 4(a) says \"x\": ok?"])
    return reg.get_approval_pack(pk["pack_id"]), pk


def test_the_risk_ranking_is_filled_in_sorted_and_readable(steps):  # noqa: F811
    pack, pk = _pack(steps)
    sev = [r.split(":", 1)[0] for r in pack.risk_rank]
    assert sev == sorted(sev, key=["high", "medium", "low"].index) and pack.risk_rank
    text = " | ".join(pack.risk_rank)
    assert "fires on" in text and "SYNTHETIC" in text and "new rule" in text and "criticality" in text
    assert any(r.startswith("medium: critic medium") for r in pack.risk_rank)
    assert pk["risk_tier"] == "medium"          # a medium finding and the synthetic backtest: not low, not high


def test_open_questions_are_the_question_text_not_an_id(steps):  # noqa: F811
    pack, _ = _pack(steps)
    assert pack.open_questions == ['Clause 4(a) says "x": ok?']

