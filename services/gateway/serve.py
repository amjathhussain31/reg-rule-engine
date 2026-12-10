"""ASGI entrypoint: `uvicorn services.gateway.serve:app`. Wires config, providers and audit from the environment.

Label store: with DATABASE_URL the labels come from the Registry (P1.4); without it an in-memory store seeded from
LABELS_JSON (development only). The gateway fails closed on any artefact it cannot label.
"""
from __future__ import annotations

import json
import os

from services.registry.labels import Label

from .adapters import FakeAdapter, OpenAICompatibleAdapter
from .app import InMemoryLabelStore, create_app
from .audit import JsonlAuditSink
from .config import load_config

cfg = load_config(os.environ.get("GATEWAY_CONFIG", "policies/models/routes.yaml"))
adapters = {}
for pid, p in cfg.providers.items():
    if p.kind == "openai_compatible":
        key = os.environ.get(p.api_key_env) if p.api_key_env else None
        adapters[pid] = OpenAICompatibleAdapter(pid, p.base_url, api_key=key, timeout_s=p.timeout_s)
    else:
        adapters[pid] = FakeAdapter(pid)
if os.environ.get("DATABASE_URL"):
    from services.registry.postgres import PostgresRegistry

    from .label_store import RegistryLabelStore
    labels = RegistryLabelStore(PostgresRegistry(os.environ["DATABASE_URL"]))
else:  # development only: no database configured
    labels = InMemoryLabelStore({k: Label.parse(v) for k, v in json.loads(os.environ.get("LABELS_JSON", "{}")).items()})
from .resilience import Resilience, ResponseCache  # noqa: E402

resilience = Resilience(retries=int(os.environ.get("GATEWAY_RETRIES", "2")),
                        cache=ResponseCache() if os.environ.get("GATEWAY_CACHE", "1") == "1" else None)
app = create_app(cfg, labels, adapters, JsonlAuditSink(os.environ.get("AUDIT_LOG", "audit-logs/gateway.jsonl")),
                 resilience)
