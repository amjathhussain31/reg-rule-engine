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
