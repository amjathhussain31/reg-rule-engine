"""Critic (spec 7.1): a second model FAMILY, read-only, one pass, findings with severities.

The gateway enforces the family split: the critic sends X-Exclude-Families = the author's family, so the route
cannot fall back to the author's model (spec 9). A critic answer that cannot be parsed is itself a finding (severity
high: a human must look), never a silent pass.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from services.contracts.protocols import GatewayClient

from .common import SYSTEM_DATA_RULE, BadOutput, delimit, family_of, parse_json

PROMPT_VERSION = "critic-v1"
SEVERITIES = ("low", "medium", "high", "critical")


@dataclass
class Finding:
    severity: str
    target: str
    message: str


@dataclass
class Critique:
    findings: list[Finding] = field(default_factory=list)
    model_used: str | None = None
    excluded_family: str | None = None

    @property
    def blocking(self) -> bool:
        return any(f.severity in ("high", "critical") for f in self.findings)


class Critic:
    def __init__(self, client: GatewayClient):
        self.client = client

    def review(self, task: str, artifacts: list[str], subject: str, payload, source_text: str,
               author_model: str | None) -> Critique:
        fam = family_of(author_model) if author_model else None
        msgs = [{"role": "system", "content": SYSTEM_DATA_RULE + " You are a critic. Check the extracted items "
                 "against the source text: missing obligations, wrong modality, wrong actor, wrong thresholds, "
                 "rules that do not implement the obligation. Report only real problems."},
                {"role": "user", "content": 'Schema: {"findings": [{"severity": "low|medium|high|critical", '
                 '"target": "<item id>", "message": "<one sentence>"}]}\n\nSubject: ' + subject + "\n\nSource:\n"
                 + delimit("source", source_text) + "\n\nItems:\n" + delimit("items", json.dumps(payload)[:30000])}]
        res = self.client.chat(task, artifacts, msgs, exclude_families=[fam] if fam else [])
        try:
            data = parse_json(res.content)
            items = data.get("findings") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise BadOutput("no findings list")
            out = []
            for f in items[:100]:
                if isinstance(f, dict) and f.get("severity") in SEVERITIES:
                    out.append(Finding(f["severity"], str(f.get("target", ""))[:120], str(f.get("message", ""))[:500]))
        except BadOutput as e:
            out = [Finding("high", subject, f"critic output unusable ({e}); a human must review")]
        return Critique(out, res.model_used, fam)
