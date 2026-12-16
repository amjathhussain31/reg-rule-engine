"""Obligation Extractor (spec 7.1): LLM + deterministic grounding, 3 repair loops, then NeedsHuman.

Every obligation it returns has passed `check_grounding` (invariant 2): the span is a verbatim substring of the cited
clause, its hash matches, and any threshold value appears in the clause. Ambiguous modality ("should", "may") becomes
a `ClarificationRequest` instead of a guess (spec 7.2).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from services.contracts.ids import make_id
from services.contracts.models import ClarificationRequest
from services.contracts.protocols import GatewayClient
from services.registry.models import Circular, GroundingError, Obligation, check_grounding, normalize_ws, span_hash

from .common import SYSTEM_DATA_RULE, bounded_repair, delimit, short_hash

PROMPT_VERSION = "extract-v1"
MAX_REPAIRS = 3
BATCH_CHARS = 3000  # clauses per model call: keeps each request small (provider token-per-minute limits, accuracy)
SCHEMA = (
    '{"obligations": [{"clause_id": "<one of the clause ids>", "modality": "MUST|MUST_NOT|SHOULD|MAY", '
    '"actor": "<who must act, snake_case>", "action": "<what, snake_case>", '
    '"span": "<the sentence that creates the obligation, copied EXACTLY from the clause>", '
    '"threshold": {"op": ">=|>|<=|<|==", "value": "<number without commas or currency>", '
    '"unit": "INR|days|..."} or null, '
    '"deadline_days": <int or null>, "automatable": "yes|partial|no"}]}'
)


@dataclass
class ExtractionResult:
    obligations: list[Obligation]
    clarifications: list[ClarificationRequest] = field(default_factory=list)
    needs_human: list[str] = field(default_factory=list)
    attempts: int = 0
    model_used: str | None = None


def _prompt(circular: Circular, clause_ids: list[str]) -> list[dict]:
    body = "\n\n".join(f"[{c.id}]\n{normalize_ws(c.text)}" for c in circular.clauses if c.id in clause_ids)
    return [
        {"role": "system", "content": SYSTEM_DATA_RULE + " You extract binding regulatory obligations. One item per "
         "distinct obligation; skip titles, definitions, repeal lists and signatures. 'shall'/'must' = MUST, "
         "'shall not'/'no ... shall' = MUST_NOT. automatable = yes if transaction monitoring can check it, partial if "
         "only part of it, no for process, facility or disclosure duties."},
        {"role": "user", "content": f"Schema:\n{SCHEMA}\n\nClauses of circular {circular.id}:\n"
         + delimit(circular.id, body)},
    ]


class ObligationExtractor:
    def __init__(self, client: GatewayClient, max_repairs: int = MAX_REPAIRS):
        self.client, self.max_repairs = client, max_repairs

    def run(self, case_id: str, circular: Circular, clause_ids: list[str] | None = None) -> ExtractionResult:
        clauses = {c.id: c for c in circular.clauses}
        wanted = [cid for cid in (clause_ids or list(clauses)) if not cid.endswith("/preamble")]
        kept: dict[str, Obligation] = {}

        def check(data) -> tuple[list[Obligation], list[str]]:
            items = data.get("obligations") if isinstance(data, dict) else None
            if not isinstance(items, list):
                return list(kept.values()), ['the JSON must be an object with an "obligations" list']
            errors: list[str] = []
            for n, it in enumerate(items[:200]):
                if not isinstance(it, dict):
                    errors.append(f"item {n}: not an object")
                    continue
                cid = it.get("clause_id")
                if cid not in clauses or cid not in wanted:
                    errors.append(f"item {n}: clause_id {str(cid)[:60]!r} is not one of the given clause ids")
                    continue
                span = str(it.get("span") or "")
                oid = "OBL-" + short_hash(cid, normalize_ws(span))
                if oid in kept:
                    continue
                try:
                    ob = Obligation(id=oid, clause_id=cid, modality=it.get("modality"), actor=str(it.get("actor"))[:80],
                                    action=str(it.get("action"))[:120], span_text=span, span_hash=span_hash(span),
                                    threshold=it.get("threshold") or None, deadline_days=it.get("deadline_days"),
                                    automatable=it.get("automatable") or "unknown", label=circular.label,
                                    extraction={"prompt_version": PROMPT_VERSION})
                    check_grounding(ob, clauses[cid])
                except GroundingError as e:
                    errors.append(f"item {n} ({cid}): {e}. Copy the span character for character from the clause.")
                    continue
                except (ValueError, TypeError) as e:
                    errors.append(f"item {n} ({cid}): invalid fields ({str(e).splitlines()[0][:200]})")
                    continue
                kept[oid] = ob
            return list(kept.values()), errors

        batches: list[list[str]] = [[]]
        size = 0
        for cid in wanted:
            n = len(normalize_ws(clauses[cid].text))
            if batches[-1] and size + n > BATCH_CHARS:
                batches.append([])
                size = 0
            batches[-1].append(cid)
            size += n
        leftover: list[str] = []
        attempts, model = 0, None
        for batch in batches:
            allowed = set(batch)

            def check_batch(data, allowed=allowed):
                if isinstance(data, dict) and isinstance(data.get("obligations"), list):
                    data = {"obligations": [it for it in data["obligations"]
                                            if not isinstance(it, dict) or it.get("clause_id") in allowed
                                            or it.get("clause_id") not in clauses]}
                return check(data)

            res = bounded_repair(self.client, "extraction", [f"circular:{circular.id}"], _prompt(circular, batch),
                                 check_batch, self.max_repairs)
            attempts += len(res.attempts)
            leftover += res.leftover_errors
            model = res.attempts[-1].model_used if res.attempts else model
        obligations = sorted(kept.values(), key=lambda o: (o.clause_id, o.id))
        obligations = [o.model_copy(update={"extraction": {**o.extraction, "model": model}}) for o in obligations]
        clar = [ClarificationRequest(
            id="clar:" + short_hash(o.id), case_id=case_id, clause_ids=[make_id("clause", o.clause_id)], blocking=False,
            question=(f"Clause {o.clause_id.split('/', 1)[-1]} says \"{o.span_text[:110].rstrip()}"
                      f"{'...' if len(o.span_text) > 110 else ''}\": the wording is '{o.modality}'. "
                      "Is this binding for us (MUST) or optional?"),
            options=["MUST", o.modality, "not applicable"]) for o in obligations if o.modality in ("SHOULD", "MAY")]
        return ExtractionResult(obligations, clar, leftover, attempts, model)
