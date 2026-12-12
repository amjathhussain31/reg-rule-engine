"""Amendments that revoke an earlier clause (spec 16.3 #2): which obligations are superseded and which live rules
rest on them and should be flagged for retirement. Deterministic text rules, no model. A flag is a proposal for a
human: nothing here retires a rule (invariants 3 and 4: any change to production goes through approval).

Recognised wording (per sentence): "paragraph 8(a) ... stands/shall stand deleted|omitted|withdrawn|repealed|
rescinded|substituted" and "delete|omit|withdraw|repeal paragraph 8(a)". A paragraph that is only mentioned
("as per paragraph 8(a)") is NOT revoked.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from services.contracts.models import RuleRef
from services.registry.models import Circular

_PARA = r"[Pp]aragraph(?:s)?\s+(?P<p>\d{1,3}(?:\([a-z]{1,4}\))*)"
_AFTER = re.compile(_PARA + r"[^.;]{0,120}?\b(?:stands?|shall\s+stand|is|are|shall\s+be|be)\s+"
                    r"(?:hereby\s+)?(?P<v>deleted|omitted|withdrawn|repealed|rescinded|substituted|replaced)", re.S)
_BEFORE = re.compile(r"\b(?:delete|omit|withdraw|repeal|rescind|substitute)\s+(?:the\s+)?(?:existing\s+)?" + _PARA,
                     re.I)


@dataclass(frozen=True)
class Supersession:
    revoked: list[str] = field(default_factory=list)          # paragraph numbers of the parent, e.g. "8(a)"
    obligation_ids: list[str] = field(default_factory=list)   # obligations that rest on a revoked paragraph
    rules_to_retire: list[RuleRef] = field(default_factory=list)


def revoked_paragraphs(amendment: Circular) -> list[str]:
    found: set[str] = set()
    for c in amendment.clauses:
        text = " ".join(c.text.split())
        found |= {m.group("p") for m in _AFTER.finditer(text)}
        found |= {m.group("p") for m in _BEFORE.finditer(text)}
    return sorted(found)


def _covers(revoked: str, clause: str) -> bool:
    """Revoking 8 revokes 8(a); revoking 8(a) does not revoke 8 or 8(b)."""
    return clause == revoked or clause.startswith(revoked + "(")


def find_supersession(amendment: Circular, parent_circular_id: str, registry) -> Supersession:
    revoked = revoked_paragraphs(amendment)
    if not revoked:
        return Supersession()
    obligations: set[str] = set()
    rules: list[RuleRef] = []
    for ref in registry.list_rules():
        prov = (registry.get_rule_version(ref).get("provenance") or {})
        if prov.get("circular") != parent_circular_id:
            continue
        if any(_covers(p, str(prov.get("clause", ""))) for p in revoked):
            rules.append(ref)
            if prov.get("obligation"):
                obligations.add(str(prov["obligation"]))
    return Supersession(revoked=revoked, obligation_ids=sorted(obligations), rules_to_retire=rules)
