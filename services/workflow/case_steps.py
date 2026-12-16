"""The case pipeline's steps on real components (P6.1). Plain Python, so they are tested without a Temporal server;
`services/workflow/temporal/activities.py` wraps each one as an activity.

Every step takes and returns IDs, hashes and small dicts (27.2): content stays in the registry. Every step writes an
audit event. Agents reach models only through the gateway client in `CaseDeps` (invariant 1: nothing here holds
deployment credentials; publishing is `services/deployment`, on the deploy queue only).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from services.agents.applicability import ApplicabilityAgent, BankProfile
from services.agents.author import RuleAuthor
from services.agents.critic import Critic
from services.agents.extractor import ObligationExtractor
from services.agents.mapper import PolicyMapper
from services.contracts import errors
from services.contracts.models import AuditEvent, CaseInfo, RuleRef
from services.contracts.protocols import GatewayClient
from services.ingestion.html_or_pdf import parse_document
from services.ingestion.status import Assessment, CircularStatus
from services.registry.labels import Label
from services.registry.models import normalize_ws
from services.retrieval.hybrid import InMemoryIndex
from services.rules.backtest import Backtester
from services.rules.service import LocalRuleService

AUTHOR_ACTOR = "agent:rule-author"


MAX_AUTHOR_CANDIDATES = 5   # obligations tried for the one rule of a case


class DocumentStore:
    """Read-only source documents under one root folder. A source is a relative path; nothing outside the root is
    served (no `..`, no absolute paths, no symlinks out)."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def get(self, source: str) -> bytes:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}", source) or ".." in source:
            raise errors.SchemaFailure("bad document reference")
        p = (self.root / source).resolve()
        if self.root not in p.parents or not p.is_file():
            raise errors.NotFound("document not found")
        return p.read_bytes()


@dataclass
class CaseDeps:
    registry: object
    audit: object
    documents: DocumentStore
    author: GatewayClient
    critic: GatewayClient
    profile: BankProfile
    backtester: Backtester
    snapshot_id: str
    index: object = field(default_factory=InMemoryIndex)
    index_texts: dict[str, str] = field(default_factory=dict)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    effective_from: date | None = None


class CaseSteps:
    def __init__(self, deps: CaseDeps):
        self.d = deps

    @staticmethod
    def _for(client, case_id: str):
        """Gateway calls carry the case id (budget, audit); a client that supports it is re-scoped per case."""
        return client.for_case(case_id) if hasattr(client, "for_case") else client

    def _audit(self, case_id: str, action: str, obj: str, *, actor: str = "orchestrator", role: str = "workflow",
               after_hash: str | None = None, **detail) -> None:
        self.d.audit.append(AuditEvent(ts=self.d.clock(), actor=actor, actor_role=role, case_id=case_id,
                                       action=action, object_ref=obj, after_hash=after_hash, detail=detail))

    # 1. intake (deterministic)
    def ingest(self, case_id: str, requested_by: str, source: str, circular_id: str) -> dict:
        self.d.registry.put_case(CaseInfo(id=case_id, requested_by=requested_by, author=AUTHOR_ACTOR))
        r = parse_document(self.d.documents.get(source), circular_id, title=circular_id, source_name=source)
        from services.ingestion.status import assess
        a = assess(r)
        self.d.registry.put_circular(r.circular)
        self._audit(case_id, "case.received", f"circular:{circular_id}", after_hash=r.circular.content_hash,
                    clause_count=len(r.circular.clauses), status=a.status.value,
                    hidden_blocks_count=len(r.hidden_text))
        return {"circular_id": circular_id, "content_hash": r.circular.content_hash,
                "clause_count": len(r.circular.clauses), "status": a.status.value, "draftable": a.draftable,
                "parent_ref": a.parent_ref, "flags": [f.value for f in a.flags]}

    # 2. applicability (rules first, LLM only if needed)
    def check_applicability(self, case_id: str, circular_id: str, status: str, parent_ref: str | None) -> dict:
        circ = self.d.registry.get_circular(circular_id)
        a = Assessment(status=CircularStatus(status), draftable=status == "live", parent_ref=parent_ref)
        app = ApplicabilityAgent(self._for(self.d.author, case_id)).run(circ, a, self.d.profile)
        self._audit(case_id, "stage.applicability", f"circular:{circular_id}", verdict=app.verdict,
                    decided_by=app.decided_by, status=app.status)
        return {"verdict": app.verdict, "decided_by": app.decided_by, "status": app.status,
                "parent_ref": app.parent_ref}

    # 3. obligations (grounded or not stored at all)
    def extract_obligations(self, case_id: str, circular_id: str) -> dict:
        circ = self.d.registry.get_circular(circular_id)
        ex = ObligationExtractor(self._for(self.d.author, case_id)).run(case_id, circ)
        ids = self.d.registry.put_obligations(case_id, ex.obligations) if ex.obligations else []
        if ex.obligations:
            cr = Critic(self._for(self.d.critic, case_id)).review(
                "extraction_critic", [f"circular:{circular_id}"], f"obligations of {circular_id}",
                [{"id": o.id, "clause": o.clause_id, "modality": o.modality, "span": o.span_text}
                 for o in ex.obligations],
                "\n".join(normalize_ws(c.text) for c in circ.clauses)[:30000], ex.model_used)
            findings = {s: sum(f.severity == s for f in cr.findings) for s in ("low", "medium", "high", "critical")}
        else:
            findings = {}
        self._audit(case_id, "obligations.extracted", f"circular:{circular_id}", actor="agent:extractor",
                    role="agent", obligations_count=len(ids), needs_human_count=len(ex.needs_human),
                    clarifications_count=len(ex.clarifications), attempts_count=ex.attempts)
        return {"obligation_ids": ids, "needs_human": len(ex.needs_human),
                "clarifications": list(dict.fromkeys(c.question for c in ex.clarifications)), "critic": findings}

    # 4. policy mapping
    def map_policies(self, case_id: str, obligation_ids: list[str]) -> list[str]:
        obs = self.d.registry.get_obligations(obligation_ids)
        texts = {**self.d.index_texts, **(self.d.index.texts() if hasattr(self.d.index, "texts") else {})}
        mapper = PolicyMapper(self._for(self.d.author, case_id), self.d.index, texts)
        out = []
        for ob in obs:
            m = mapper.run(ob)
            # No policy corpus and nothing cited: the mapper was shown no bank text, so the mapping holds only what the
            # public circular said. Any corpus keeps the registry's INTERNAL default (fail closed); citing a policy
            # still raises it to INTERNAL inside the registry.
            public = (not texts or mapper.refused) and not m.policy_clause_ids and not m.rule_ids
            out.append(self.d.registry.put_mapping(case_id, m, Label.PUBLIC if public else Label.INTERNAL))
            self._audit(case_id, "mapping.created", m.id, actor="agent:mapper", role="agent", verdict=m.verdict)
        return out

    # 5. rule authoring (one rule per case: the first automatable obligation without coverage)
    def author_rule(self, case_id: str, mapping_ids: list[str], draftable: bool) -> dict | None:
        if not draftable:
            return None
        maps = self.d.registry.get_mappings(mapping_ids)
        order = {"yes": 0, "partial": 1}
        cands = []
        for m in maps:
            if m.verdict in ("NON_AUTOMATABLE", "COVERED"):
                continue
            ob = self.d.registry.get_obligations([m.obligation_id.split(":", 1)[1]])[0]
            if ob.automatable in order:
                cands.append(((order[ob.automatable], ob.threshold is None, ob.clause_id), ob, m))
        if not cands:
            return None
        # measurable first: fully automatable, then with a threshold (a monitorable limit), then clause order.
        # One rule per case, but a model may rightly answer "unsupported" (the DSL has no notification or
        # process fields): try the next candidates, a few at most, instead of giving up on the first.
        res = None
        for _, ob, m in sorted(cands, key=lambda t: t[0])[:MAX_AUTHOR_CANDIDATES]:
            clause = self.d.registry.get_clause(ob.clause_id)
            context = self._clause_family(ob.clause_id) or normalize_ws(clause.text)
            circular_id = ob.clause_id.split("/", 1)[0]
            res = RuleAuthor(self._for(self.d.author, case_id), LocalRuleService(registry=self.d.registry),
                             effective_from=self.d.effective_from).run(ob, circular_id, m, True, clause_text=context)
            if res.rule is not None:
                break
            self._audit(case_id, "stage.authoring_failed", f"obligation:{ob.id}", actor=AUTHOR_ACTOR, role="agent",
                        attempts_count=res.attempts)
        if res is None or res.rule is None:
            return None
        ref = self.d.registry.put_rule_version(res.rule, case_id, AUTHOR_ACTOR)
        # mappings are immutable: a follow-up mapping links the obligation to the drafted rule (lineage, invariant 3)
        import uuid

        from services.contracts.ids import make_id, rule_artifact_id
        linked = m.model_copy(update={
            "id": make_id("mapping", str(uuid.uuid5(uuid.UUID(m.id.split(":", 1)[1]), ref.rule_hash))),
            "rule_ids": [rule_artifact_id(ref.rule_id, ref.version)], "backtestable": True})
        self.d.registry.put_mapping(case_id, linked)
        self._audit(case_id, "rule.drafted", f"rule:{ref.rule_id}@{ref.version}", actor=AUTHOR_ACTOR, role="agent",
                    after_hash=ref.rule_hash, attempts_count=res.attempts)
        return ref.model_dump()

    def _clause_family(self, clause_id: str) -> str:
        """The whole top-level clause (e.g. 8 with 8(a) and 8(b)): sibling sentences often qualify a limit."""
        circ_id, path = clause_id.split("/", 1)
        top = re.match(r"[^(/]+", path).group(0)
        circ = self.d.registry.get_circular(circ_id)
        texts = [normalize_ws(c.text) for c in circ.clauses
                 if c.id.split("/", 1)[1] == top or c.id.split("/", 1)[1].startswith(top + "(")]
        return "\n".join(texts)[:6000]

    # 6. validation (the compiler)
    def validate_rule(self, case_id: str, ref: dict) -> dict:
        r = RuleRef(**ref)
        rep = LocalRuleService(registry=self.d.registry).validate(self.d.registry.get_rule_version(r))
        if rep.ok and rep.rule_hash != r.rule_hash:
            raise errors.Conflict("stored rule does not hash to its reference")
        self._audit(case_id, "rule.validated", f"rule:{r.rule_id}@{r.version}", after_hash=r.rule_hash, ok=rep.ok,
                    errors_count=sum(x.severity == "error" for x in rep.diagnostics))
        return {"ok": rep.ok, "rule_hash": rep.rule_hash}

    # 7. backtest (pinned snapshot, reproducible triple)
    def run_backtest(self, case_id: str, ref: dict) -> dict:
        r = RuleRef(**ref)
        rep = self.d.backtester.backtest(r, self.d.snapshot_id, case_id=case_id)
        impact_id = self.d.registry.put_impact_report(rep, case_id)
        self._audit(case_id, "backtest.completed", impact_id, after_hash=rep.result_hash, fires_count=rep.fires,
                    records_count=rep.records)
        return {"impact_id": impact_id, "result_hash": rep.result_hash, "fires": rep.fires, "records": rep.records,
                "evaluators_agree": "NOT_CROSS_CHECKED" not in rep.guardrail_flags}

    # 8. evidence pack (deterministic)
    def build_evidence_pack(self, case_id: str, ref: dict, impact_id: str, critic: dict | None = None,
                            clarifications: list[str] | None = None) -> dict:
        from services.evidence.pack import PackBuilder

        findings = [f"{sev}: {n} critic finding(s) on the obligations" for sev, n in (critic or {}).items() if n]
        pack = PackBuilder(self.d.registry).build(case_id, RuleRef(**ref), impact_id,
                                                  open_questions=list(clarifications or []),
                                                  critic_findings=findings)
        tier = PackBuilder.risk_tier(pack)
        self._audit(case_id, "pack.built", pack.id, risk_tier=tier, risks_count=len(pack.risk_rank))
        return {"pack_id": pack.id, "risk_tier": tier}
