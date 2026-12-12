"""Scripted gateway client for agent tests: returns canned answers in order and records every call."""
import json
from pathlib import Path

from services.contracts.models import ChatResult
from services.ingestion.pdf import parse_pdf

ROOT = Path(__file__).resolve().parents[1]


class ScriptedClient:
    def __init__(self, *answers, model="cloud-strong"):
        self.answers = [a if isinstance(a, str) else json.dumps(a) for a in answers]
        self.calls: list[dict] = []
        self.model = model

    def chat(self, task, input_artifacts, messages, exclude_families=()):
        self.calls.append({"task": task, "artifacts": list(input_artifacts), "messages": list(messages),
                           "exclude": list(exclude_families)})
        content = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        return ChatResult(content=content, model_used=self.model, data_class="public")


def sample(name: str, cid: str):
    return parse_pdf((ROOT / "samples" / "rbi" / name).read_bytes(), cid, cid)


class TaskClient:
    """Answers by task name: {task: answer or callable(messages)}; records every call."""

    def __init__(self, answers: dict, model="cloud-strong"):
        self.answers, self.model, self.calls = answers, model, []

    def chat(self, task, input_artifacts, messages, exclude_families=()):
        self.calls.append({"task": task, "artifacts": list(input_artifacts), "exclude": list(exclude_families)})
        a = self.answers[task]
        a = a(messages) if callable(a) else a
        return ChatResult(content=a if isinstance(a, str) else json.dumps(a), model_used=self.model,
                          data_class="public")


GOOD_8A_RULE = {
    "scope": {"currency": "INR", "timezone": "Asia/Kolkata"},
    "when": "txn.mandate == 'recurring' && txn.auth != 'afa' && "
            "((txn.purpose in ['insurance', 'mutual_fund', 'card_bill'] && txn.amount > 100000) || "
            "(!(txn.purpose in ['insurance', 'mutual_fund', 'card_bill']) && txn.amount > 15000))",
    "action": {"type": "raise_alert", "queue": "EMANDATE", "severity": "high"},
    "effective": {"from": "2026-04-21"}, "rationale": "Recurring debit above the AFA-free limit without AFA."}


def emandate_extraction(messages):
    """Grounded obligations for whatever e-mandate clauses this batch contains (gold set spans)."""
    gold = json.loads((ROOT / "data" / "gold" / "agents_v1.json").read_text())["circulars"][0]
    prompt = messages[-1]["content"] if messages[-1]["role"] == "user" else messages[1]["content"]
    import re
    cid = re.search(r'<document id="([^"]+)">', prompt).group(1)   # works for any circular id given to the sample
    items = [{"clause_id": f"{cid}/{g['clause']}", "modality": g["modality"], "actor": g["actor"],
              "action": "act", "span": g["span"], "threshold": g.get("threshold"), "automatable": g["automatable"]}
             for g in gold["obligations"] if f"[{cid}/{g['clause']}]" in prompt]
    return {"obligations": items}
