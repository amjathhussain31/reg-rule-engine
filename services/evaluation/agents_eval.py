"""P5 evaluation (spec 7.3, targets in 1.4): runs the agents on the gold set and measures
grounding rate, critical-obligation recall, overall precision, applicability accuracy and rule compile rate.

The report holds ids, counts, verdicts and hashes; obligation spans are public RBI text, but the report still keeps
only clause ids and match flags (it may later run on INTERNAL data).
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from services.agents.applicability import ApplicabilityAgent, BankProfile
from services.agents.author import RuleAuthor
from services.agents.critic import Critic
from services.agents.extractor import ObligationExtractor
from services.contracts.protocols import GatewayClient
from services.ingestion.pdf import parse_pdf
from services.ingestion.status import assess
from services.registry.models import GroundingError, check_grounding, normalize_ws

ROOT = Path(__file__).resolve().parents[2]
GOLD = ROOT / "data" / "gold" / "agents_v1.json"
TARGETS = {"grounding_rate": 1.0, "critical_recall": 0.95, "precision": 0.90, "applicability_accuracy": 0.95,
           "compile_rate": 0.90}
_W = re.compile(r"[a-z0-9]+")


def _toks(t: str) -> set[str]:
    return set(_W.findall(t.lower()))


def matches(gold_span: str, gold_clause: str, ob_span: str, ob_clause: str) -> bool:
    if gold_clause != ob_clause:
        return False
    g, o = normalize_ws(gold_span).lower(), normalize_ws(ob_span).lower()
    if g in o or o in g:
        return True
    a, b = _toks(g), _toks(o)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.5


@dataclass
class CircularReport:
    circular: str
    status: str
    extracted: int = 0
    grounded: int = 0
    matched_extracted: int = 0
    gold_total: int = 0
    gold_found: int = 0
    critical_total: int = 0
    critical_found: int = 0
    missed: list[str] = field(default_factory=list)          # gold clause ids not found
    extra: list[str] = field(default_factory=list)           # extracted clause ids not in gold
    applicability: dict[str, dict] = field(default_factory=dict)
    rules_attempted: int = 0
    rules_compiled: int = 0
    rule_attempts: list[int] = field(default_factory=list)
    rules_semantic_ok: int = 0
    critic_findings: dict[str, int] = field(default_factory=dict)
    needs_human: int = 0
    clarifications: int = 0


def evaluate(author: GatewayClient, critic: GatewayClient | None = None, gold_path: Path = GOLD,
             only: list[str] | None = None, on_artifact=lambda artifact_id, label: None) -> dict:
    """`on_artifact(id, label)` is told about every derived artefact (obligations inherit the circular's label), so
    a label store can serve it to the gateway (in production the Registry does this)."""
    gold = json.loads(gold_path.read_text())
    profiles = {k: BankProfile(id=k, **v) for k, v in gold["profiles"].items()}
    reports: list[CircularReport] = []
    for c in gold["circulars"]:
        if only and c["id"] not in only:
            continue
        r = parse_pdf((ROOT / "samples" / c["file"]).read_bytes(), c["id"], c["id"])
        a = assess(r)
        rep = CircularReport(c["id"], a.status.value)
        for pid, prof in profiles.items():
            app = ApplicabilityAgent(author).run(r.circular, a, prof)
            rep.applicability[pid] = {"expected": c["applicability"][pid], "got": app.verdict,
                                      "decided_by": app.decided_by, "ok": app.verdict == c["applicability"][pid]}
        ex = ObligationExtractor(author).run("eval", r.circular)
        clauses = {cl.id: cl for cl in r.circular.clauses}
        for o in ex.obligations:
            on_artifact(f"obligation:{o.id}", r.circular.label)
        rep.extracted, rep.needs_human = len(ex.obligations), len(ex.needs_human)
        rep.clarifications = len(ex.clarifications)
        for o in ex.obligations:
            try:
                check_grounding(o, clauses[o.clause_id])
                rep.grounded += 1
            except (GroundingError, KeyError):
                pass
        gold_obs = [(f"{c['id']}/{g['clause']}", g) for g in c["obligations"]]
        rep.gold_total, rep.critical_total = len(gold_obs), sum(g["critical"] for _, g in gold_obs)
        for gc, g in gold_obs:
            if any(matches(g["span"], gc, o.span_text, o.clause_id) for o in ex.obligations):
                rep.gold_found += 1
                rep.critical_found += g["critical"]
            else:
                rep.missed.append(gc.split("/", 1)[1])
        for o in ex.obligations:
            if any(matches(g["span"], gc, o.span_text, o.clause_id) for gc, g in gold_obs):
                rep.matched_extracted += 1
            else:
                rep.extra.append(o.clause_id.split("/", 1)[1])
        if critic is not None and ex.obligations:
            cr = Critic(critic).review("extraction_critic", [f"circular:{c['id']}"], f"obligations of {c['id']}",
                                       [{"id": o.id, "clause": o.clause_id, "modality": o.modality, "span": o.span_text}
                                        for o in ex.obligations],
                                       "\n".join(normalize_ws(x.text) for x in r.circular.clauses)[:30000],
                                       ex.model_used)
            for f in cr.findings:
                rep.critic_findings[f.severity] = rep.critic_findings.get(f.severity, 0) + 1
        # rules: one per gold rule example, authored from the matching extracted obligation
        for gr in c.get("rules", []):
            gc = f"{c['id']}/{gr['obligation_clause']}"
            cand = [o for o in ex.obligations if o.clause_id == gc and o.automatable in ("yes", "partial")]
            if not cand:
                continue
            rep.rules_attempted += 1
            res = RuleAuthor(author, effective_from=date(2026, 4, 21)).run(
                cand[0], c["id"], draftable=a.draftable, clause_text=normalize_ws(clauses[gc].text))
            rep.rule_attempts.append(res.attempts)
            ok = bool(res.rule and res.report and res.report.ok)
            rep.rules_compiled += ok
            if ok:
                rep.rules_semantic_ok += behaves_as_gold(res.rule, gr)
        reports.append(rep)
    return summarise(reports)


def gold_records(spec: dict) -> tuple[list[dict], set[str]]:
    """Gold rule records -> DSL records (both evaluators read these) and the ids that must fire."""
    from datetime import datetime
    from decimal import Decimal

    base = {"txn.ts": datetime(2026, 5, 1, 10), "txn.currency": "INR", "txn.channel": "online", "txn.country": "IN",
            "customer_id": "C1", "account_id": "A1", "customer.segment": "retail", "customer.risk": "low",
            "account.age_days": 100}
    recs, want = [], set()
    for kind in ("fires_on", "silent_on"):
        for i, g in enumerate(spec[kind]):
            rid = f"{kind[0]}{i}"
            recs.append({**base, "txn.id": rid, "txn.type": g["txn.type"], "txn.amount": Decimal(g["txn.amount"]),
                         "txn.mandate": "recurring" if g["txn.is_recurring"] else None,
                         "txn.auth": "afa" if g["txn.afa"] else "none", "txn.purpose": g["txn.mcc_class"]})
            if kind == "fires_on":
                want.add(rid)
    return recs, want


def behaves_as_gold(rule: dict, spec: dict) -> bool:
    """Run the drafted rule on the gold records with BOTH evaluators; true iff they agree and match the gold set."""
    from services.rules.dsl.differential import load_connection, run_sql
    from services.rules.dsl.evaluate import evaluate_rule
    from services.rules.dsl.schema import validate_rule

    recs, want = gold_records(spec)
    c = validate_rule(rule)
    py = evaluate_rule(c, recs)
    sql = run_sql(c, load_connection(recs))
    return py == sql and {k for k, v in py.items() if v} == want


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summarise(reports: list[CircularReport]) -> dict:
    tot = {k: sum(getattr(r, k) for r in reports) for k in
           ("extracted", "grounded", "matched_extracted", "gold_total", "gold_found", "critical_total",
            "critical_found", "rules_attempted", "rules_compiled", "rules_semantic_ok")}
    apps = [v for r in reports for v in r.applicability.values()]
    metrics = {
        "grounding_rate": _ratio(tot["grounded"], tot["extracted"]),
        "critical_recall": _ratio(tot["critical_found"], tot["critical_total"]),
        "recall": _ratio(tot["gold_found"], tot["gold_total"]),
        "precision": _ratio(tot["matched_extracted"], tot["extracted"]),
        "applicability_accuracy": _ratio(sum(a["ok"] for a in apps), len(apps)),
        "compile_rate": _ratio(tot["rules_compiled"], tot["rules_attempted"]),
        "rule_semantic_match": _ratio(tot["rules_semantic_ok"], tot["rules_attempted"]),
    }
    verdict = {k: (None if metrics[k] is None else metrics[k] >= t) for k, t in TARGETS.items()}
    return {"metrics": metrics, "targets": TARGETS, "meets_target": verdict, "totals": tot,
            "circulars": [asdict(r) for r in reports]}
