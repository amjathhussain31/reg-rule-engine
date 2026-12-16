"""What became of each obligation (shown in the console): a rule was drafted, it is a process control, it cannot be
automated, or it does not apply. Pure function over what the registry already holds: no model call, no guesswork."""
from __future__ import annotations

from services.registry.models import Obligation

LABELS = {
    "rule_drafted": "Rule drafted",
    "process_control": "Process control",
    "not_automatable": "Not automatable",
    "not_drafted": "Automatable, no rule in this case",
    "covered": "Already covered by policy",
    "not_applicable": "Not applicable",
}


def outcome(ob: Obligation, mapping, rule_obligation_id: str | None, rule_id: str | None,
            applicability: str | None) -> dict:
    """`mapping`: the obligation's policy mapping or None; `rule_obligation_id`: the obligation the case's rule was
    drafted from; `applicability`: the circular's verdict (`applies`, `not_applicable`, `ambiguous`...)."""
    if applicability and applicability != "applies":
        return _out("not_applicable", f"The circular does not apply to this bank ({applicability}); no rule.")
    if rule_obligation_id == ob.id:
        return _out("rule_drafted", f"Rule {rule_id} was drafted from this obligation and backtested.")
    verdict = getattr(mapping, "verdict", None)
    if verdict == "COVERED":
        return _out("covered", "An existing bank policy or rule already meets this obligation: no new rule is needed.")
    if ob.automatable == "no" or verdict == "NON_AUTOMATABLE":
        return _out("process_control", "A process, facility or disclosure duty: it cannot be measured on transaction "
                    "data, so it is ticketed for a human owner instead of a rule.")
    if ob.automatable == "yes":
        return _out("not_drafted", "Measurable on transaction data, but one case drafts one rule: this one was not "
                    "chosen (or the model judged the rule language unable to express it). Run it as its own case.")
    return _out("not_automatable", "Only partly measurable on transaction data (or not classified): no rule was "
                "drafted; a human decides how to control it.")


def _out(kind: str, reason: str) -> dict:
    return {"outcome": kind, "outcome_label": LABELS[kind], "reason": reason}
