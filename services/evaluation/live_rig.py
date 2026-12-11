"""In-process gateway wired to the real provider (Groq), for live evaluation runs and live tests.

The provider key is read from the environment by the adapter and never printed. Only artefacts registered here as
PUBLIC can be sent (the RBI samples); everything else gets no label and the gateway refuses it.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import secrets

import yaml
from fastapi.testclient import TestClient

from services.gateway.adapters import OpenAICompatibleAdapter
from services.gateway.app import InMemoryLabelStore, create_app
from services.gateway.audit import InMemoryAuditSink
from services.gateway.client import HttpGatewayClient
from services.gateway.config import GatewayConfig
from services.registry.labels import Label


@contextlib.contextmanager
def live_clients(case_id: str, public_artifacts: list[str], timeout_s: float = 120):
    """Yields (author_client, critic_client, audit). Fresh random service tokens per run."""
    tok_a, tok_c = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    raw = yaml.safe_load(open("policies/models/routes.yaml"))
    raw["agents"]["extractor"]["token_sha256"] = hashlib.sha256(tok_a.encode()).hexdigest()
    raw["agents"]["critic"]["token_sha256"] = hashlib.sha256(tok_c.encode()).hexdigest()
    cfg = GatewayConfig.model_validate(raw)
    p = cfg.providers["groq"]
    adapters = {"groq": OpenAICompatibleAdapter("groq", p.base_url, os.environ[p.api_key_env], timeout_s=timeout_s)}
    audit = InMemoryAuditSink()
    labels = InMemoryLabelStore({a: Label.PUBLIC for a in public_artifacts})
    with TestClient(create_app(cfg, labels, adapters, audit)) as http:
        yield (HttpGatewayClient("http://gw", tok_a, case_id, client=http, timeout_s=timeout_s),
               HttpGatewayClient("http://gw", tok_c, case_id, client=http, timeout_s=timeout_s), audit, labels)


class PatientClient:
    """Evaluation only: waits and retries when the free-tier provider rate-limits (HTTP 429 -> 502 from the gateway).
    Production retry policy stays in the gateway and Temporal; this wrapper is never used by services."""

    def __init__(self, inner: HttpGatewayClient, waits=(20, 40, 60, 90), sleep=None):
        import time

        self.inner, self.waits, self.sleep = inner, waits, sleep or time.sleep
        self.retries = 0

    def chat(self, task, input_artifacts, messages, exclude_families=()):
        from services.contracts.errors import TransientProviderError

        for w in (*self.waits, None):
            try:
                return self.inner.chat(task, input_artifacts, messages, exclude_families=exclude_families)
            except TransientProviderError:
                if w is None:
                    raise
                self.retries += 1
                self.sleep(w)
