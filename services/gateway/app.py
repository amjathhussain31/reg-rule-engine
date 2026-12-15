"""Model gateway: one governed, audited, swappable entry point for every LLM call.

Decision flow (see design doc 29.6): authenticate -> derive data class from the labels of the
input artefacts (never from the caller) -> filter candidates by policy -> check budget ->
call with failover among ALLOWED candidates only -> audit (hashes, not text) -> respond.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime
from typing import Protocol

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from services.registry.labels import Label, join

from .adapters import ProviderAdapter, ProviderError
from .audit import AuditRecord, AuditSink
from .config import GatewayConfig
from .policy import Denied, eligible_models
from .resilience import Resilience
from .telemetry import Telemetry


class LabelStoreUnavailable(Exception):
    """The label store could not answer. The gateway must deny (fail closed), never guess a label."""


class LabelStore(Protocol):
    def get(self, artifact_id: str) -> Label | None: ...


class InMemoryLabelStore:
    def __init__(self, labels: dict[str, Label] | None = None):
        self.labels = dict(labels or {})

    def get(self, artifact_id: str) -> Label | None:
        return self.labels.get(artifact_id)


def _sha(obj) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _ok(call_id: str, model_name: str, content: str, usage: dict, mid: str, data_class: str,
        chain: list[str]) -> JSONResponse:
    payload = {"id": call_id, "object": "chat.completion", "model": model_name,
               "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
               "usage": usage}
    return JSONResponse(content=payload, headers={
        "X-Model-Used": mid, "X-Data-Class": data_class, "X-Failover-Chain": ",".join(chain)})


def create_app(cfg: GatewayConfig, labels: LabelStore, adapters: dict[str, ProviderAdapter],
               audit: AuditSink, resilience: Resilience | None = None,
               telemetry: Telemetry | None = None) -> FastAPI:
    res = resilience or Resilience()
    tel = telemetry or Telemetry()
    app = FastAPI(title="Model Gateway", version="0.1.0")
    spent: dict[str, int] = {}  # case_id -> tokens used (in-memory for Sprint 1; Postgres later)

    def authenticate(authorization: str | None) -> str | None:
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        digest = hashlib.sha256(authorization[7:].strip().encode()).hexdigest()
        for agent, a in cfg.agents.items():
            if hmac.compare_digest(digest, a.token_sha256):
                return agent
        return None

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "deployment_mode": cfg.global_.deployment_mode}

    @app.get("/v1/health/models")
    async def model_health(authorization: str | None = Header(default=None)):
        if authenticate(authorization) is None:
            return _error(401, "unauthenticated", "invalid or missing service token")
        return {"breakers": res.health(), "cache_entries": res.cache.size() if res.cache else 0}

    @app.get("/v1/metrics")
    async def metrics(authorization: str | None = Header(default=None)):
        if authenticate(authorization) is None:
            return _error(401, "unauthenticated", "invalid or missing service token")
        return {"metrics": tel.snapshot()}

    @app.get("/metrics")
    async def prometheus():
        """Prometheus scrape: counts and states only, from a fixed label vocabulary (no ids, no text). Unauthenticated
        on purpose so Prometheus holds no service token; the port is bound to localhost / the compose network."""
        from fastapi.responses import PlainTextResponse

        from services.observability.prom import from_snapshot, render
        fams = from_snapshot(tel.snapshot())
        fams.append(("regengine_gateway_circuit_open", "gauge", "1 when this model's circuit breaker is open",
                     [({"model": m}, 1 if st == "open" else 0) for m, st in res.health().items()]))
        return PlainTextResponse(render(fams), media_type="text/plain; version=0.0.4")

    @app.post("/v1/chat/completions")
    async def chat(request: Request,
                   authorization: str | None = Header(default=None),
                   x_case_id: str | None = Header(default=None),
                   x_task: str | None = Header(default=None),
                   x_input_artifacts: str | None = Header(default=None),
                   x_exclude_families: str | None = Header(default=None)):
        call_id, t0 = str(uuid.uuid4()), time.monotonic()
        span = tel.tracer.start_span("gateway.chat")
        agent = authenticate(authorization)
        artifacts = [a.strip() for a in (x_input_artifacts or "").split(",") if a.strip()]
        rec = AuditRecord(call_id=call_id, ts=datetime.now(UTC).isoformat(), agent=agent or "unauthenticated",
                          case_id=x_case_id or "", task=x_task or "", input_artifacts=artifacts,
                          deployment_mode=cfg.global_.deployment_mode, outcome="denied")

        def finish(resp: JSONResponse, **kw) -> JSONResponse:
            for k, v in kw.items():
                setattr(rec, k, v)
            rec.latency_ms = int((time.monotonic() - t0) * 1000)
            audit.write(rec)
            # only a task the agent may run becomes an attribute: caller-chosen strings must not grow cardinality
            task_attr = rec.task if agent and rec.task in cfg.agents[agent].tasks else ""
            tel.record(outcome=rec.outcome, task=task_attr, data_class=rec.data_class,
                       model=rec.model_used, provider=rec.provider, latency_ms=rec.latency_ms, tokens=rec.tokens or 0)
            tel.end_span(span, outcome=rec.outcome, task=task_attr, data_class=rec.data_class,
                         model=rec.model_used, provider=rec.provider)
            span.end()
            return resp

        if agent is None:
            return finish(_error(401, "unauthenticated", "invalid or missing service token"), reason="bad token")
        if not (x_case_id and x_task):
            return finish(_error(400, "missing_headers", "X-Case-Id and X-Task are required"), reason="headers")
        if x_task not in cfg.agents[agent].tasks:
            return finish(_error(403, "task_not_allowed", f"agent {agent!r} may not run task {x_task!r}"),
                          reason="task not allowed")
        if not artifacts:
            return finish(_error(403, "unlabelled_input", "X-Input-Artifacts is required: every prompt must name "
                                 "its labelled inputs"), reason="no input artifacts")
        artifacts = list(dict.fromkeys(artifacts))
        if len(artifacts) > 50:
            return finish(_error(400, "too_many_artifacts", "at most 50 input artefacts per request"),
                          reason="too many artifacts")
        try:
            looked_up = [labels.get(a) for a in artifacts]
        except LabelStoreUnavailable:
            return finish(_error(503, "label_store_unavailable", "the label store cannot be reached; failing closed"),
                          outcome="label_store_unavailable", reason="label store down")
        if any(lbl is None for lbl in looked_up):
            return finish(_error(403, "unlabelled_input", "an input artefact has no classification label"),
                          reason="unknown artifact")
        data_class = join(looked_up)  # an agent can never assert a lower class than its inputs
        rec.data_class = data_class.name.lower()

        try:
            body = await request.json()
            messages = body["messages"] if isinstance(body, dict) else None
        except (ValueError, KeyError):
            messages = None
        if not isinstance(messages, list) or not messages:
            return finish(_error(400, "bad_request", "body must contain a non-empty 'messages' list"),
                          reason="bad body")

        excl = frozenset(f.strip() for f in (x_exclude_families or "").split(",") if f.strip())
        try:
            candidates = eligible_models(cfg, x_task, data_class, excl)
        except Denied as d:
            return finish(_error(d.status, d.code, str(d)), reason=d.code)
        rec.candidates = candidates
        if not candidates:
            return finish(_error(503, "policy_unavailable", "no approved model is allowed for this data class"),
                          outcome="policy_unavailable", reason="no eligible model")
        if spent.get(x_case_id, 0) >= cfg.global_.max_tokens_per_case:
            return finish(_error(429, "budget_exceeded", "token budget for this case is exhausted"),
                          outcome="budget_exceeded", reason="budget")

        rec.input_hash = _sha(messages)
        max_tokens = body.get("max_tokens")
        if max_tokens is not None and (isinstance(max_tokens, bool) or not isinstance(max_tokens, int)
                                       or not 1 <= max_tokens <= 32768):
            return finish(_error(400, "bad_request", "max_tokens must be an integer from 1 to 32768"),
                          reason="bad max_tokens")
        chain: list[str] = []
        for mid in candidates:
            m = cfg.models[mid]
            cache_key = (x_task, mid, rec.input_hash, max_tokens, cfg.global_.temperature)
            if res.cache is not None:
                hit = res.cache.get(rec.data_class, cache_key)
                if hit is not None:  # same data class, same approved model: no provider call, no tokens spent
                    chain.append(f"{mid}:cache")
                    return finish(_ok(call_id, m.model_name, hit[0], hit[1], mid, rec.data_class, chain),
                                  outcome="ok", model_used=mid, provider=m.provider, failover_chain=chain,
                                  output_hash=_sha(hit[0]), tokens=0, reason=None)
            try:
                result = await res.call(mid, lambda m=m: adapters[m.provider].complete(
                    m.model_name, messages, cfg.global_.temperature, max_tokens))
            except ProviderError as e:
                chain.append(f"{mid}:{'circuit_open' if 'circuit open' in str(e) else 'failed'}")
                rec.reason = str(e)
                continue
            chain.append(f"{mid}:ok")
            tokens = int(result.usage.get("total_tokens", 0))
            spent[x_case_id] = spent.get(x_case_id, 0) + tokens
            if res.cache is not None:
                res.cache.put(rec.data_class, cache_key, result.content, result.usage)
            return finish(_ok(call_id, m.model_name, result.content, result.usage, mid, rec.data_class, chain),
                          outcome="ok", model_used=mid, provider=m.provider, failover_chain=chain,
                          output_hash=_sha(result.content), tokens=tokens, reason=None)
        return finish(_error(502, "all_providers_failed", "every allowed provider failed"),
                      outcome="all_providers_failed", failover_chain=chain)

    return app
