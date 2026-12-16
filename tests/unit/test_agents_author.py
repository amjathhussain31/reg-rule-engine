from datetime import date

from services.agents.author import RuleAuthor
from services.contracts.models import Mapping
from services.registry.models import Obligation, span_hash
from tests.agents_helpers import ScriptedClient
from tests.helpers import fires, rec

SPAN = "Transactions above this amount shall be subject to AFA."
OB = Obligation(id="OBL-AFA1", clause_id="RBI-EMANDATE-2026/8(a)", modality="MUST", actor="issuer",
                action="require_afa", span_text=SPAN, span_hash=span_hash(SPAN), automatable="yes",
                threshold={"op": ">", "value": "15000", "unit": "INR"})
GOOD = {"scope": {"currency": "INR", "timezone": "Asia/Kolkata"},
        "when": "txn.mandate == 'recurring' && txn.auth != 'afa' && "
                "((txn.purpose in ['insurance', 'mutual_fund', 'card_bill'] && txn.amount > 100000) || "
                "(!(txn.purpose in ['insurance', 'mutual_fund', 'card_bill']) && txn.amount > 15000))",
        "action": {"type": "raise_alert", "queue": "EMANDATE", "severity": "high"},
        "effective": {"from": "2026-04-21"}, "rationale": "Recurring debit above the AFA-free limit without AFA."}


def author(*answers):
    c = ScriptedClient(*answers)
    return RuleAuthor(c, effective_from=date(2026, 4, 21)), c


def test_valid_rule_gets_forced_draft_status_and_provenance_from_the_obligation():
    a, c = author({**GOOD, "status": "live", "provenance": {"circular": "evil"}})
    r = a.run(OB, "RBI-EMANDATE-2026")
    assert r.report.ok and r.rule["status"] == "draft" and r.rule["provenance"]["obligation"] == "OBL-AFA1"
    assert r.rule["provenance"]["span_hash"] == OB.span_hash and r.rule["provenance"]["clause"] == "8(a)"
    assert c.calls[0]["task"] == "rule_authoring" and c.calls[0]["artifacts"] == ["obligation:OBL-AFA1"]


def test_compiler_errors_drive_the_repair_loop():
    a, c = author({**GOOD, "when": "txn.mandat == 'recurring'"}, GOOD)
    r = a.run(OB, "RBI-EMANDATE-2026")
    assert r.report.ok and r.attempts == 2 and "txn.mandat" in c.calls[1]["messages"][-1]["content"]


def test_budget_exhausted_returns_no_rule_and_unsupported_is_not_approximated():
    a, _ = author({**GOOD, "when": "nonsense ((("})
    r = a.run(OB, "RBI-EMANDATE-2026")
    assert r.rule is None and r.attempts == 4 and r.errors
    a2, _ = author({"unsupported": "time of the pre-transaction notification"})
    r2 = a2.run(OB, "RBI-EMANDATE-2026")
    assert r2.rule is None and "notification" in r2.unsupported


def test_not_draftable_or_non_automatable_never_calls_the_model():
    a, c = author(GOOD)
    assert a.run(OB, "X", draftable=False).rule is None
    m = Mapping(id="mapping:123e4567-e89b-42d3-a456-426614174001", obligation_id="obligation:OBL-AFA1",
                verdict="NON_AUTOMATABLE", backtestable=False)
    assert a.run(OB, "X", mapping=m).rule is None and c.calls == []


def test_the_gold_rule_behaves_as_the_gold_set_says_on_both_evaluators():
    import json
    from pathlib import Path
    gold = json.loads((Path(__file__).resolve().parents[2] / "data/gold/agents_v1.json").read_text())
    spec = gold["circulars"][0]["rules"][0]
    a, _ = author(GOOD)
    rule = a.run(OB, "RBI-EMANDATE-2026").rule
    recs = [rec(i, "2026-05-01T10:00:00", txn__id=f"f{i}", **_gold(r)) for i, r in enumerate(spec["fires_on"])]
    recs += [rec(i + 50, "2026-05-01T10:00:00", txn__id=f"s{i}", **_gold(r)) for i, r in enumerate(spec["silent_on"])]
    got = fires(rule, recs)
    assert {k for k, v in got.items() if v} == {f"f{i}" for i in range(len(spec["fires_on"]))}


def _gold(r):
    """Gold records use the gold set's names; map them onto the DSL fields."""
    from decimal import Decimal
    return {"txn__type": r["txn.type"], "txn__amount": Decimal(r["txn.amount"]),
            "txn__mandate": "recurring" if r["txn.is_recurring"] else None,
            "txn__auth": "afa" if r["txn.afa"] else "none", "txn__purpose": r["txn.mcc_class"]}


def test_a_rule_about_recurring_payments_must_say_so_in_its_condition():
    """The first real model run drafted clause 8(a) without txn.mandate: it alerted on EVERY payment above 15,000
    without AFA (42 % of the demo data). The author now feeds that back as an error and the model repairs it."""
    broad = {**GOOD, "when": "txn.amount > 15000 && txn.auth != 'afa'"}
    a, c = author(broad, GOOD)
    clause = "All recurring transactions may be authorised without AFA up to 15,000."
    r = a.run(OB, "RBI-EMANDATE-2026", clause_text=clause)
    assert r.report.ok and r.attempts == 2 and r.rule["when"] == GOOD["when"]
    assert "txn.mandate == 'recurring'" in c.calls[1]["messages"][-1]["content"]


def test_the_mandate_condition_is_not_demanded_when_the_obligation_is_not_about_mandates():
    text = "A cash deposit above 10 lakh shall be reported."
    ob = OB.model_copy(update={"span_text": text, "span_hash": span_hash(text)})
    a, _ = author({**GOOD, "when": "txn.type == 'cash_deposit' && txn.amount > 1000000"})
    assert a.run(ob, "X").attempts == 1
