"""The evaluation harness, driven by a scripted 'perfect' model, measures what it should."""
import json

from services.agents.author import RuleAuthor  # noqa: F401  (import check)
from services.evaluation.agents_eval import GOLD, evaluate, matches
from tests.agents_helpers import ScriptedClient
from tests.unit.test_agents_author import GOOD

GOLD_DATA = json.loads(GOLD.read_text())


class PerfectModel(ScriptedClient):
    """Answers each task from the gold set (applicability is decided by rules and never reaches it)."""

    def __init__(self, drop: int = 0, extra: bool = False):
        super().__init__("{}")
        self.drop, self.extra = drop, extra

    def chat(self, task, input_artifacts, messages, exclude_families=()):
        self.calls.append({"task": task})
        from services.contracts.models import ChatResult
        if task == "extraction":
            cid = input_artifacts[0].split(":", 1)[1]
            c = next(x for x in GOLD_DATA["circulars"] if x["id"] == cid)
            items = [{"clause_id": f"{cid}/{g['clause']}", "modality": g["modality"], "actor": g["actor"],
                      "action": "x", "span": g["span"], "threshold": g.get("threshold"),
                      "automatable": g["automatable"]}
                     for g in c["obligations"][self.drop:]]
            if self.extra and cid == "RBI-EMANDATE-2026":
                items.append({"clause_id": f"{cid}/1(b)", "modality": "MUST", "actor": "x", "action": "y",
                              "span": "These Directions shall be effective immediately.", "automatable": "no"})
            return ChatResult(content=json.dumps({"obligations": items}), model_used="cloud-strong",
                              data_class="public")
        if task == "rule_authoring":
            return ChatResult(content=json.dumps(GOOD), model_used="cloud-strong", data_class="public")
        return ChatResult(content='{"findings": []}', model_used="cloud-fast", data_class="public")


def test_perfect_model_meets_every_target():
    rep = evaluate(PerfectModel(), PerfectModel())
    m = rep["metrics"]
    assert m["grounding_rate"] == 1.0 and m["critical_recall"] == 1.0 and m["precision"] == 1.0
    assert m["applicability_accuracy"] == 1.0 and m["compile_rate"] == 1.0 and m["rule_semantic_match"] == 1.0
    assert all(rep["meets_target"].values())


def test_missed_and_extra_obligations_lower_recall_and_precision():
    rep = evaluate(PerfectModel(drop=1, extra=True), None)
    m = rep["metrics"]
    assert m["recall"] < 1.0 and m["precision"] < 1.0
    em = rep["circulars"][0]
    assert em["missed"][0] == "4(a)" and "1(b)" in em["extra"]


def test_span_matching_is_per_clause_and_tolerant_to_trimming():
    assert matches("The issuer shall do X.", "C/1", "the issuer shall do x", "C/1")
    assert not matches("The issuer shall do X.", "C/1", "The issuer shall do X.", "C/2")


def test_a_rule_that_compiles_but_misses_the_recurring_condition_is_not_a_semantic_match():
    from services.evaluation.agents_eval import behaves_as_gold
    spec = GOLD_DATA["circulars"][0]["rules"][0]
    sloppy = {**GOOD, "id": "R-X", "version": 1, "status": "draft", "dsl_version": "1.0",
              "provenance": {"circular": "C", "clause": "8(a)", "obligation": "OBL-X", "span_hash": "sha256:ab"},
              "when": "txn.amount > 15000 && txn.auth != 'afa'"}
    good = {**sloppy, "when": GOOD["when"]}
    assert behaves_as_gold(good, spec) and not behaves_as_gold(sloppy, spec)
