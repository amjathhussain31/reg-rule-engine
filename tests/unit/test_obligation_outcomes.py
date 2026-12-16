"""Item 3 (2026-12-16): every obligation shows what became of it, with a reason."""
from types import SimpleNamespace

from services.api.outcomes import outcome
from services.registry.models import Obligation, span_hash

T = "The issuer shall do the thing."


def ob(oid="OBL-1", automatable="yes"):
    return Obligation(id=oid, clause_id="C/1", modality="MUST", actor="issuer", action="x", span_text=T,
                      span_hash=span_hash(T), automatable=automatable)


def test_the_obligation_the_rule_was_drafted_from():
    r = outcome(ob(), None, "OBL-1", "R-1", "applies")
    assert r["outcome"] == "rule_drafted" and "R-1" in r["reason"]


def test_a_process_duty_is_a_process_control_and_a_covered_one_is_covered():
    assert outcome(ob(automatable="no"), None, "OBL-9", "R-1", "applies")["outcome"] == "process_control"
    nm = SimpleNamespace(verdict="NON_AUTOMATABLE")
    assert outcome(ob(automatable="partial"), nm, None, None, "applies")["outcome"] == "process_control"
    assert outcome(ob(), SimpleNamespace(verdict="COVERED"), "OBL-9", "R-1", "applies")["outcome"] == "covered"


def test_partial_or_unknown_is_not_automatable_and_a_measurable_one_without_a_rule_says_why():
    assert outcome(ob(automatable="partial"), None, "OBL-9", "R-1", "applies")["outcome"] == "not_automatable"
    assert outcome(ob(automatable="unknown"), None, None, None, "applies")["outcome"] == "not_automatable"
    r = outcome(ob(), None, "OBL-9", "R-1", "applies")
    assert r["outcome"] == "not_drafted" and "one rule" in r["reason"]


def test_a_circular_that_does_not_apply_makes_everything_not_applicable():
    r = outcome(ob(), None, None, None, "not_applicable")
    assert r["outcome"] == "not_applicable" and r["outcome_label"] == "Not applicable"
