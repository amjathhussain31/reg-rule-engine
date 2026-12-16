"""Policy Mapper (spec 7.1, 4.4 step 4): hybrid retrieval over policies and rules + LLM verdict, 2 repair loops.

Verdicts: COVERED, PARTIAL, GAP, CONFLICT, NON_AUTOMATABLE.
- `automatable == "no"` obligations (process, facility, disclosure duties) are NON_AUTOMATABLE without a model call;
  they are ticketed, never forced into rules (spec 7.2).
- The model sees only the retrieved hits and may cite only those (a citation outside the hits is a repair error);
  `policy_hashes` and `rule_ids` come from the index, never from the model (RAG poisoning, threat T3).
- A mapping that cites policies is at least INTERNAL; the Registry enforces that label (P1.1).
"""
from __future__ import annotations

import uuid

from services.contracts.errors import PolicyUnavailable
from services.contracts.ids import make_id
from services.contracts.models import Mapping
from services.contracts.protocols import GatewayClient
from services.registry.models import Obligation
from services.retrieval.hybrid import Hit, Index

from .common import SYSTEM_DATA_RULE, bounded_repair, delimit

PROMPT_VERSION = "mapping-v1"
MAX_REPAIRS = 2
VERDICTS = ("COVERED", "PARTIAL", "GAP", "CONFLICT")
_NS = uuid.UUID("5b0c3d1e-6a43-4c1b-9f55-1f0e2b7a9c10")


def mapping_id(ob: Obligation, index_version: str) -> str:
    return make_id("mapping", str(uuid.uuid5(_NS, f"{ob.id}|{PROMPT_VERSION}|{index_version}")))


class PolicyMapper:
    def __init__(self, client: GatewayClient, index: Index, texts: dict[str, str], index_version: str = "v1",
                 k: int = 5, max_repairs: int = MAX_REPAIRS, required_fields=None):
        """`texts`: doc id -> text of every indexed document (the mapper quotes hits to the model)."""
        self.client, self.index, self.texts, self.k = client, index, texts, k
        self.index_version, self.max_repairs = index_version, max_repairs
        self.refused = False   # True when the LAST run() was refused by the gateway (no model may read policy text)
        self.required_fields = required_fields or (lambda ob: [])

    def run(self, ob: Obligation) -> Mapping:
        self.refused = False
        mid = mapping_id(ob, self.index_version)
        oid = make_id("obligation", ob.id)
        fields = list(self.required_fields(ob))
        if ob.automatable == "no":
            return Mapping(id=mid, obligation_id=oid, verdict="NON_AUTOMATABLE", backtestable=False,
                           explanation="process, facility or disclosure duty: ticketed for a human, not a rule")
        hits: list[Hit] = self.index.search(f"{ob.action.replace('_', ' ')} {ob.span_text}", k=self.k)
        by_id = {h.doc_id: h for h in hits}
        if not hits:
            # Nothing was retrieved, so nothing could be cited, and COVERED / PARTIAL / CONFLICT all require a
            # citation: GAP is the only verdict the checks below would accept. No model call is needed (and a free-tier
            # rate limit on 20+ pointless calls once failed a whole case).
            return Mapping(id=mid, obligation_id=oid, verdict="GAP", backtestable=bool(fields), required_fields=fields,
                           explanation="no existing policy clause or monitoring rule matched this obligation")
        quoted = "\n\n".join(f"[{h.doc_id}] ({h.kind})\n{self.texts.get(h.doc_id, '')}" for h in hits) or "(no hits)"
        msgs = [{"role": "system", "content": SYSTEM_DATA_RULE + " Compare a regulatory obligation with the bank's "
                 "existing policy clauses and monitoring rules. COVERED: fully met; PARTIAL: partly; GAP: nothing "
                 "covers it; CONFLICT: a policy or rule contradicts it."},
                {"role": "user", "content": 'Schema: {"verdict": "COVERED|PARTIAL|GAP|CONFLICT", "cited": '
                 '["<ids from the hits that support the verdict>"], "explanation": "<one or two sentences>"}\n\n'
                 f"Obligation {ob.id} ({ob.modality}, actor {ob.actor}):\n" + delimit(ob.id, ob.span_text)
                 + "\n\nRetrieved hits:\n" + delimit("hits", quoted)}]

        def check(d):
            if not isinstance(d, dict) or d.get("verdict") not in VERDICTS:
                return None, [f"verdict must be one of {', '.join(VERDICTS)}"]
            cited = [c for c in d.get("cited") or [] if isinstance(c, str)]
            bad = [c for c in cited if c not in by_id]
            errs = [f"cited id {c[:80]!r} is not among the retrieved hits" for c in bad]
            if d["verdict"] in ("COVERED", "PARTIAL", "CONFLICT") and not [c for c in cited if c in by_id]:
                errs.append(f"{d['verdict']} must cite at least one retrieved hit")
            return (d["verdict"], [c for c in cited if c in by_id], str(d.get("explanation", ""))[:1000]), errs

        # EVERY quoted hit is a named input artefact, so the gateway joins its label into the data class (P9.2
        # review B1): policy text is INTERNAL at least; an unregistered id is refused (fail closed).
        artifacts = [make_id("obligation", ob.id)] + [f"{h.kind}:{h.doc_id}" for h in hits]
        try:
            res = bounded_repair(self.client, "policy_mapping", artifacts, msgs, check, self.max_repairs)
        except PolicyUnavailable:
            # The gateway refused: bank policy text is INTERNAL and no approved model on this deployment may read it
            # (ADR 0001; e.g. a public-only provider). Nothing was sent, so nothing is cited and nothing leaks. The case
            # must go on without a policy comparison, saying so; a human compares the policies.
            self.refused = True
            return Mapping(id=mid, obligation_id=oid, verdict="GAP", backtestable=bool(fields), required_fields=fields,
                           explanation="not compared with bank policies: policy text is internal and no approved model "
                                       "may read it on this deployment; a human must compare the policies")
        if res.value is None or res.leftover_errors:
            return Mapping(id=mid, obligation_id=oid, verdict="GAP", backtestable=bool(fields), required_fields=fields,
                           explanation="mapping could not be validated; treated as GAP for a human to review")
        verdict, cited, expl = res.value
        pol = [by_id[c] for c in cited if by_id[c].kind == "policy"]
        rules = [by_id[c] for c in cited if by_id[c].kind == "rule"]
        return Mapping(id=mid, obligation_id=oid, verdict=verdict, policy_clause_ids=[h.doc_id for h in pol],
                       policy_hashes=sorted({h.ref for h in pol}), rule_ids=[], explanation=expl,
                       required_fields=fields, backtestable=bool(fields) or bool(rules))
