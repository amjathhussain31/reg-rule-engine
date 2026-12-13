"""Applicability agent (spec 7.1/7.2): deterministic pre-filter first, LLM only for what rules cannot decide.

Pre-filter (no model call):
1. A WITHDRAWN or SUBSUMED circular never applies on its own (status from ingestion, P4.3); a subsumed one points
   to its parent so the case can follow it.
2. The circular's applicability clause names entity types and instruments; the bank profile names its licence,
   roles and products. No overlap at all -> `not_applies`; a clear entity-type and instrument match -> `applies`.
3. Anything else -> the LLM, which must cite clause ids of this circular; an answer that cites unknown clauses or
   is not valid JSON after one repair becomes `ambiguous` (a human decides), never a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from services.contracts import errors
from services.contracts.ids import make_id
from services.contracts.models import Applicability, ApplicabilityReason
from services.contracts.protocols import GatewayClient
from services.ingestion.status import Assessment, CircularStatus
from services.registry.models import Circular, normalize_ws

from .common import SYSTEM_DATA_RULE, bounded_repair, delimit

PROMPT_VERSION = "applicability-v1"

# words in an applicability clause -> profile terms they refer to
ENTITY_TERMS = {
    "bank": {"scheduled_commercial_bank", "small_finance_bank", "payments_bank", "cooperative_bank"},
    "banks": {"scheduled_commercial_bank", "small_finance_bank", "payments_bank", "cooperative_bank"},
    "regulated entities": {"scheduled_commercial_bank", "small_finance_bank", "payments_bank", "cooperative_bank",
                           "nbfc"},
    "nbfc": {"nbfc"},
    "payment system providers": {"payment_system_provider", "payment_system_operator"},
    "payment system operators": {"payment_system_operator"},
    "payment system participants": {"payment_system_participant", "issuer", "acquirer"},
    "issuer": {"issuer"},
    "acquirer": {"acquirer"},
}
INSTRUMENT_TERMS = {"cards": "cards", "card": "cards", "ppi": "ppi", "upi": "upi", "deposits": "deposits",
                    "loans": "loans", "cash": "cash"}


_PROFILE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass
class BankProfile:
    id: str
    licence: str
    products: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    geography: str = "IN"

    @property
    def terms(self) -> set[str]:
        return {self.licence, *self.roles}


def _applicability_clause(c: Circular):
    for cl in c.clauses:
        if re.search(r"\bapplicab", normalize_ws(cl.text)[:120], re.I):
            return cl
    return None


def prefilter(circular: Circular, a: Assessment, p: BankProfile) -> Applicability | None:
    cid = make_id("circular", circular.id)
    if a.status is not CircularStatus.LIVE:
        why = "withdrawn" if a.status is CircularStatus.WITHDRAWN else f"subsumed within {a.parent_ref}"
        return Applicability(circular_id=cid, verdict="not_applies", status=a.status.value, parent_ref=a.parent_ref,
                             decided_by="rules", explanation=f"circular is {why}: it is not applied on its own; "
                             + ("follow the parent circular" if a.parent_ref else "no live rule may come from it"))
    cl = _applicability_clause(circular)
    if cl is None:
        return None
    text = normalize_ws(cl.text).lower()
    named_entities = set().union(*[v for k, v in ENTITY_TERMS.items() if re.search(rf"\b{k}\b", text)] or [set()])
    named_instruments = {v for k, v in INSTRUMENT_TERMS.items() if re.search(rf"\b{k}\b", text)}
    entity_hit = bool(named_entities & p.terms)
    instr_hit = not named_instruments or bool(named_instruments & set(p.products))
    reason = [ApplicabilityReason(clause_id=make_id("clause", cl.id), confidence="1",
                                  profile_fields_used=["licence", "roles", "products"])]
    if named_entities and not entity_hit and not instr_hit:
        return Applicability(circular_id=cid, verdict="not_applies", reasons=reason, decided_by="rules",
                             explanation="the applicability clause names no entity type, role or product of this bank")
    if entity_hit and instr_hit and named_instruments:
        return Applicability(circular_id=cid, verdict="applies", reasons=reason, decided_by="rules",
                             explanation="the applicability clause names this bank's role and one of its products")
    return None


class ApplicabilityAgent:
    def __init__(self, client: GatewayClient, max_repairs: int = 1):
        self.client, self.max_repairs = client, max_repairs

    def run(self, circular: Circular, assessment: Assessment, profile: BankProfile) -> Applicability:
        decided = prefilter(circular, assessment, profile)
        if decided is not None:
            return decided
        clause_ids = {c.id for c in circular.clauses}
        cid = make_id("circular", circular.id)
        body = "\n\n".join(f"[{c.id}]\n{normalize_ws(c.text)}" for c in circular.clauses[:40])
        msgs = [{"role": "system", "content": SYSTEM_DATA_RULE + " Decide whether the circular applies to the bank "
                 "profile. Say 'ambiguous' when the text does not settle it."},
                {"role": "user", "content": 'Schema: {"verdict": "applies|not_applies|ambiguous", '
                 '"reasons": [{"clause_id": "<clause id>", "confidence": "<0..1>"}], "explanation": "<one sentence>"}'
                 f"\n\nBank profile: licence={profile.licence}; roles={profile.roles}; products={profile.products}; "
                 f"geography={profile.geography}\n\n" + delimit(circular.id, body)}]

        def check(d):
            errs = []
            if not isinstance(d, dict) or d.get("verdict") not in ("applies", "not_applies", "ambiguous"):
                return None, ["verdict must be applies, not_applies or ambiguous"]
            reasons = []
            for r in d.get("reasons") or []:
                if not isinstance(r, dict) or r.get("clause_id") not in clause_ids:
                    errs.append(f"reason cites an unknown clause id: {str(r)[:80]}")
                    continue
                try:
                    reasons.append(ApplicabilityReason(clause_id=make_id("clause", r["clause_id"]),
                                                       confidence=str(r.get("confidence", "0.5")),
                                                       profile_fields_used=["licence", "roles", "products"]))
                except ValueError as e:
                    errs.append(f"bad reason: {str(e).splitlines()[0][:120]}")
            if d["verdict"] != "ambiguous" and not reasons:
                errs.append("a decided verdict must cite at least one clause id")
            return Applicability(circular_id=cid, verdict=d["verdict"], reasons=reasons, decided_by="llm",
                                 explanation=str(d.get("explanation", ""))[:2000]), errs

        # The bank profile is bank configuration, not public text: it is a NAMED input artefact (`profile:<id>`) so the
        # gateway joins its label (INTERNAL) into the data class of this call (P9.2 review, applicability). A route
        # that may not carry INTERNAL data (every cloud model today) refuses the call: the verdict is then "ambiguous"
        # and a human decides; the profile is never sent under a PUBLIC label.
        if not _PROFILE_ID.match(profile.id):
            return Applicability(circular_id=cid, verdict="ambiguous", decided_by="rules",
                                 explanation="the bank profile id is not a valid artefact id; a human must decide")
        try:
            res = bounded_repair(self.client, "applicability", [f"circular:{circular.id}", f"profile:{profile.id}"],
                                 msgs, check, self.max_repairs)
        except (errors.PolicyViolation, errors.PolicyUnavailable):
            return Applicability(circular_id=cid, verdict="ambiguous", decided_by="rules",
                                 explanation="no model route may receive the bank profile; a human must decide")
        if res.leftover_errors or res.value is None:
            return Applicability(circular_id=cid, verdict="ambiguous", decided_by="llm",
                                 explanation="the model's answer could not be validated; a human must decide")
        return res.value
