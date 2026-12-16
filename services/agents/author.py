"""Rule Author (spec 7.1): LLM + compiler feedback, 3 repair loops (`RuleService.validate` is the compiler).

The author only DRAFTS: `status` is forced to "draft" and `provenance` is filled from the grounded obligation, never
from the model (lineage, invariant 3). An obligation whose circular is not draftable (withdrawn/subsumed) or whose
mapping is NON_AUTOMATABLE gets no rule. Fields that the DSL does not have are reported, not approximated.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date

from services.contracts.models import Mapping, ValidationReport
from services.contracts.protocols import GatewayClient
from services.registry.models import Obligation
from services.rules.dsl.fields import FIELDS
from services.rules.service import LocalRuleService

from .common import SYSTEM_DATA_RULE, bounded_repair, delimit, short_hash

PROMPT_VERSION = "author-v1"
MAX_REPAIRS = 3
EXAMPLE = {
    "dsl_version": "1.0", "id": "AML-CTR-001", "version": 1, "status": "draft",
    "scope": {"currency": "INR", "timezone": "Asia/Kolkata"},
    "when": "txn.type == 'cash_deposit'",
    "aggregate": {"fn": "sum", "field": "txn.amount", "over": "24h", "window": "sliding",
                  "group_by": ["customer_id"], "op": ">=", "value": "1000000.00"},
    "action": {"type": "raise_alert", "queue": "CTR", "severity": "medium"},
    "effective": {"from": "2027-01-01"},
    "rationale": "Daily cash deposits at or above the reporting threshold.",
}
GRAMMAR = ("Expression language for 'when': field names below, string literals in single quotes, decimal literals "
           "(no commas, no currency), comparison == != < <= > >=, logic && || !, membership x in ['a','b'], "
           "is_null(x). Money is a decimal string. 'aggregate' is optional (omit it for a per-transaction rule). "
           "Every field you use must be in the field list; if the obligation needs a fact that is not there, answer "
           '{"unsupported": "<missing fact>"} instead of approximating.')


FIELD_NOTES = {
    "txn.type": "transaction type, e.g. 'cash_deposit', 'card_purchase', 'upi_payment', 'wire'",
    "txn.amount": "amount in the transaction currency (decimal)",
    "txn.channel": "'branch', 'atm', 'online', ...",
    "txn.mandate": "'recurring' when the transaction is executed under an e-mandate / standing instruction, else NULL",
    "txn.auth": "'afa' when an additional factor of authentication was validated for THIS transaction, 'none' if not",
    "txn.purpose": "'insurance', 'mutual_fund', 'card_bill' (credit card bill payment) or 'retail'",
    "customer.segment": "'retail', 'sme', 'corp'",
    "customer.risk": "'low', 'medium', 'high'",
}


@dataclass
class AuthorResult:
    rule: dict | None
    report: ValidationReport | None
    attempts: int = 0
    unsupported: str | None = None
    errors: list[str] = field(default_factory=list)


_MANDATE_WORDS = re.compile(r"recurring|e-?\s?mandate|standing instruction", re.IGNORECASE)


def scope_errors(rule: dict, ob: Obligation, clause_text: str | None) -> list[str]:
    """A rule drafted from an obligation about recurring / e-mandate payments must say so in its condition. Found on the
    first real model run: clause 8(a) ("All recurring transactions may be authorised without AFA up to 15,000 ...") gave
    a rule on every INR payment above 15,000 without AFA, which fired on 42 % of the demo data. The obligation's own
    sentence may not name the mandate ("Transactions above this amount ..."), so the whole clause is searched."""
    if not _MANDATE_WORDS.search(ob.span_text + " " + (clause_text or "")):
        return []
    if "txn.mandate" in str(rule.get("when", "")):
        return []
    return ["scope: the obligation concerns recurring / e-mandate payments, so the condition must include "
            "txn.mandate == 'recurring' (otherwise the rule alerts on every payment)"]


class RuleAuthor:
    def __init__(self, client: GatewayClient, service: LocalRuleService | None = None, max_repairs: int = MAX_REPAIRS,
                 effective_from: date | None = None):
        self.client, self.svc, self.max_repairs = client, service or LocalRuleService(), max_repairs
        self.effective_from = effective_from or date.today()

    def run(self, ob: Obligation, circular_id: str, mapping: Mapping | None = None, draftable: bool = True,
            clause_text: str | None = None) -> AuthorResult:
        if not draftable:
            return AuthorResult(None, None, errors=["circular is not draftable (withdrawn or subsumed)"])
        if mapping is not None and mapping.verdict in ("NON_AUTOMATABLE", "COVERED"):
            return AuthorResult(None, None, errors=[f"mapping verdict {mapping.verdict}: no new rule is drafted"])
        rule_id = "R-" + short_hash(ob.id, n=8)
        prov = {"circular": circular_id, "clause": ob.clause_id.split("/", 1)[-1], "obligation": ob.id,
                "span_hash": ob.span_hash}
        fields = "\n".join(f"- {f.name} ({f.type.value}{', nullable' if f.nullable else ''})"
                           + (f": {FIELD_NOTES[f.name]}" if f.name in FIELD_NOTES else "")
                           for f in FIELDS.values() if f.expr_usable)
        msgs = [{"role": "system", "content": SYSTEM_DATA_RULE + " You draft a transaction-monitoring rule in a JSON "
                 "DSL that raises an alert when the obligation is NOT met (a breach). " + GRAMMAR},
                {"role": "user", "content": f"Fields:\n{fields}\n\nExample rule:\n{json.dumps(EXAMPLE)}\n\n"
                 f"Use id {rule_id!r}, version 1, status 'draft', effective.from '{self.effective_from}'. "
                 "Return the rule JSON (no provenance; it is added for you).\n\nObligation "
                 f"({ob.modality}, actor {ob.actor}, "
                 f"threshold {ob.threshold.model_dump() if ob.threshold else None}):\n"
                 + delimit(ob.id, ob.span_text)
                 + (f"\n\nWhole clause, for context:\n{delimit(ob.clause_id, clause_text)}" if clause_text else "")
                 + (f"\n\nPolicy mapping: {mapping.verdict}: {mapping.explanation}" if mapping else "")}]
        out: dict = {}

        def check(d):
            if isinstance(d, dict) and isinstance(d.get("unsupported"), str):
                out["unsupported"] = d["unsupported"][:300]
                return None, []
            if not isinstance(d, dict):
                return None, ["the answer must be one JSON object (the rule)"]
            rule = {**d, "id": rule_id, "version": 1, "status": "draft", "dsl_version": "1.0", "provenance": prov}
            rep = self.svc.validate(rule)
            out["report"] = rep
            errs = [f"{x.path or ''} {x.code}: {x.message}"[:300] for x in rep.diagnostics if x.severity == "error"]
            errs += [f"lint {x.code}: {x.message}"[:300] for x in rep.lint if x.severity == "error"]
            errs += scope_errors(rule, ob, clause_text)
            return rule, errs

        artifacts = [f"obligation:{ob.id}"] + ([mapping.id] if mapping else [])   # the mapping text is quoted too
        res = bounded_repair(self.client, "rule_authoring", artifacts, msgs, check, self.max_repairs)
        if "unsupported" in out:
            return AuthorResult(None, None, len(res.attempts), unsupported=out["unsupported"])
        if res.leftover_errors or res.value is None:
            return AuthorResult(None, out.get("report"), len(res.attempts), errors=res.leftover_errors)
        return AuthorResult(res.value, out["report"], len(res.attempts))
