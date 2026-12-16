"""SCRIPTED model gateway for demos when no real model is available (e.g. a provider's daily limit is used up).

    GATEWAY_URL=http://gateway-scripted:8000 docker compose --profile app --profile scripted up -d

It answers the agents' tasks with the fixed answers the Docker-free demo uses (gold-set obligations for the e-mandate
circular, the known-good 8(a) rule, "no existing policy matched", "no critic findings"). It is NOT a model, it applies
no data-class policy and calls no provider: never run it in a real deployment. Everything downstream of the model
answers (grounding checks, validation, backtest, approvals, rollout, monitoring) is the real code.
"""
from __future__ import annotations

import json
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tests.agents_helpers import GOOD_8A_RULE, emandate_extraction

app = FastAPI(title="SCRIPTED gateway (demo only)")
LOG: list[str] = []
COUNTS: dict[str, int] = {}


def answer(task: str, messages: list[dict]):
    if task == "extraction":
        return emandate_extraction(messages)
    if task == "policy_mapping":
        # cite the best retrieved policy clause when there is one (a scripted stand-in for the model's judgement)
        text = " ".join(m.get("content", "") for m in messages)
        hits = re.findall(r"^\[(pc:[0-9a-f]+)\] \(policy\)", text, re.M)
        if hits:
            return {"verdict": "PARTIAL", "cited": hits[:1],
                    "explanation": "scripted: the retrieved bank policy clause covers part of this obligation"}
        return {"verdict": "GAP", "cited": [], "explanation": "scripted: no existing policy matched"}
    if task == "rule_authoring":
        return GOOD_8A_RULE
    if re.search(r"critic", task):
        return {"findings": []}
    return None


@app.get("/healthz")
def healthz():
    return {"status": "ok", "scripted": True}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    task = request.headers.get("x-task", "")
    body = await request.json()
    out = answer(task, body.get("messages", []))
    if out is None:
        return JSONResponse(status_code=400, content={"error": {"code": "unknown_task",
                                                                "message": f"no scripted answer for {task!r}"}})
    LOG.append(task)
    COUNTS[task] = COUNTS.get(task, 0) + 1
    return JSONResponse(content={"choices": [{"message": {"role": "assistant", "content": json.dumps(out)}}]},
                        headers={"X-Model-Used": "scripted-demo", "X-Data-Class": "public"})


@app.get("/metrics")
def metrics():
    """Prometheus: demo requests per task. Scraped as its own job (`gateway-scripted`, traffic=demo) so demo and test
    runs never reach the real gateway's counters. No tokens: a scripted answer has none."""
    from fastapi.responses import PlainTextResponse

    from services.observability.prom import render
    fam = ("gateway_requests_total", "counter", "scripted demo requests by task",
           [({"task": t, "outcome": "ok", "model": "scripted-demo"}, n) for t, n in sorted(COUNTS.items())])
    return PlainTextResponse(render([fam]), media_type="text/plain; version=0.0.4")
