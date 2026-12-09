"""Audit records for every gateway call. Prompt and response text are NEVER stored here, only hashes."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel


class AuditRecord(BaseModel):
    call_id: str
    ts: str
    agent: str
    case_id: str
    task: str
    data_class: str | None = None
    input_artifacts: list[str]
    deployment_mode: str
    candidates: list[str] = []
    failover_chain: list[str] = []
    model_used: str | None = None
    provider: str | None = None
    input_hash: str | None = None
    output_hash: str | None = None
    tokens: int | None = None
    latency_ms: int | None = None
    outcome: str  # ok, denied, policy_unavailable, all_providers_failed, budget_exceeded
    reason: str | None = None


class AuditSink(Protocol):
    def write(self, record: AuditRecord) -> None: ...


class InMemoryAuditSink:
    def __init__(self):
        self.records: list[AuditRecord] = []

    def write(self, record: AuditRecord) -> None:
        self.records.append(record)


class JsonlAuditSink:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: AuditRecord) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.model_dump(), sort_keys=True) + "\n")
