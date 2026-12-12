"""System edge (P9.5, spec 11): an A2A facade and a read-only MCP endpoint. Nothing in the control path depends on it.

Written from the spec's description, NOT checked against the A2A or MCP specifications (marked [U] in the Master
Context): JSON-RPC 2.0 over HTTPS, a signed Agent Card, allow-listed peers, a per-peer rate limit. Two A2A skills only:
`submit_circular` (starts a case; a human still approves everything) and `query_impact` (read). MCP exposes read-only
tools only. No tool or skill can approve, reject, deploy, roll back or halt: the lists are closed and tested.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from services.contracts import errors
from services.contracts.models import RuleRef
from services.registry.labels import Label

A2A_SKILLS = ("submit_circular", "query_impact")
MCP_TOOLS = {
    "get_case": "Stage, circular and rule reference of a case.",
    "get_obligations": "Obligations of a case (ids, modality, automatable; text only where the label allows).",
    "get_impact": "Backtest impact report of the case's rule.",
    "get_lineage": "Lineage ids of the case's rule (clause to deployment).",
}
MAX_BODY = 12 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def signed_agent_card(base_url: str, key: Ed25519PrivateKey) -> dict:
    card = {
        "name": "Regulatory rule engine",
        "version": "0.1.0",
        "url": base_url + "/a2a",
        "capabilities": {"streaming": False},
        "skills": [
            {"id": "submit_circular", "description": "Start a case from a circular (draft only; a human approves)"},
            {"id": "query_impact", "description": "Read the backtest impact of a case's rule"},
        ],
        "authentication": {"schemes": ["bearer"]},
    }
    return {**card, "signature": base64.b64encode(key.sign(canonical(card))).decode()}


def verify_agent_card(card: dict, public_key) -> bool:
    body = {k: v for k, v in card.items() if k != "signature"}
    try:
        public_key.verify(base64.b64decode(card["signature"]), canonical(body))
        return True
    except Exception:  # noqa: BLE001
        return False


class RateLimit:
    def __init__(self, per_minute: int, clock=time.monotonic):
        self.n, self.clock, self.hits = per_minute, clock, {}

    def allow(self, who: str) -> bool:
        now = self.clock()
        q = [t for t in self.hits.get(who, []) if now - t < 60]
        ok = len(q) < self.n
        if ok:
            q.append(now)
        self.hits[who] = q
        return ok


def _rpc_err(rid, code: int, msg: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}}
    )


def create_edge_app(
    *,
    port,
    registry,
    authenticate,
    peers: set[str],
    signing_key: Ed25519PrivateKey,
    base_url: str = "https://regengine.invalid",
    upload_root=None,
    per_minute: int = 30,
) -> FastAPI:
    """`peers`: allow-list of subjects (stable ids) that may call the edge at all."""
    app = FastAPI(title="Edge (A2A + MCP)", version="0.1.0")

    @app.middleware("http")
    async def _body_cap(request, call_next):   # P9.2 review M4: refuse oversized bodies before they are read
        n = request.headers.get("content-length", "0")
        if not n.isdigit() or int(n) > (MAX_BODY):
            err = {"error": {"code": "too_large", "message": "request too large"}}
            return JSONResponse(status_code=413, content=err)
        return await call_next(request)
    limit = RateLimit(per_minute)
    card = signed_agent_card(base_url, signing_key)

    def caller(authorization):
        if not authorization or not authorization.lower().startswith("bearer "):
            return None, _rpc_err(None, -32001, "unauthenticated", 401)
        p = authenticate(authorization[7:].strip())
        if p is None:
            return None, _rpc_err(None, -32001, "unauthenticated", 401)
        if p.subject not in peers:
            return None, _rpc_err(None, -32002, "peer is not allow-listed", 403)
        if not limit.allow(p.subject):
            return None, _rpc_err(None, -32003, "rate limit exceeded", 429)
        return p, None

    def readable(artifact: str) -> bool:
        try:
            return registry.label_of(artifact) < Label.RESTRICTED
        except errors.NotFound:
            return False   # unknown label: fail closed

    def impact(case_id: str, p) -> dict:
        if not p.roles & {"approver", "auditor"}:
            raise errors.PolicyViolation("needs the approver or auditor role")
        st = port.status(case_id)
        rep = registry.get_impact_report(st["impact_id"])
        # External agents are models: nothing derived from RESTRICTED (real) data leaves, not even aggregates
        # (P9.2 review B3). Only PUBLIC or INTERNAL-labelled reports are served at the edge.
        if not readable(rep.id):
            raise errors.PolicyViolation("this report is RESTRICTED and is not served to external agents")
        return rep.model_dump(mode="json")

    @app.get("/.well-known/agent.json")
    async def agent_card():
        return card

    @app.post("/a2a")
    async def a2a(request: Request, authorization: str | None = Header(default=None)):
        p, bad = caller(authorization)
        if bad:
            return bad
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _rpc_err(None, -32600, "request too large", 413)
        try:
            req = json.loads(raw)
            rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        except (ValueError, AttributeError):
            return _rpc_err(None, -32700, "parse error")
        if method != "tasks/send" or params.get("skill") not in A2A_SKILLS:
            return _rpc_err(rid, -32601, f"only tasks/send with skills {list(A2A_SKILLS)} is supported")
        try:
            if params["skill"] == "submit_circular":
                if "analyst" not in p.roles:
                    raise errors.PolicyViolation("needs the analyst role")
                data = base64.b64decode(str(params.get("content_b64", "")), validate=True)
                cid, case_id = str(params.get("circular_id", "")), str(params.get("case_id", ""))
                if not (_ID.match(cid) and _ID.match(case_id)):   # ids reach prompts: same rule as the REST API
                    raise errors.SchemaFailure("circular_id and case_id must be 1-64 safe characters")
                if upload_root is None:
                    raise errors.SchemaFailure("submitting is not configured on this edge")
                if not data or len(data) > 10 * 1024 * 1024 or not cid or not case_id:
                    raise errors.SchemaFailure("circular_id, case_id and a document up to 10 MB are required")
                name = "uploads/" + hashlib.sha256(data).hexdigest() + (".pdf" if data.startswith(b"%PDF-") else ".txt")
                (upload_root / "uploads").mkdir(parents=True, exist_ok=True)
                (upload_root / name).write_bytes(data)
                port.start(case_id, cid, p.subject, name)
                result = {"state": "submitted", "case_id": case_id, "stage": port.status(case_id)["stage"]}
            else:
                result = {"state": "completed", "impact": impact(str(params.get("case_id", "")), p)}
        except (errors.NotFound, errors.Conflict, errors.PolicyViolation, errors.SchemaFailure, ValueError) as e:
            return _rpc_err(rid, -32000, f"{type(e).__name__}: {str(e)[:200]}")
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    @app.post("/mcp")
    async def mcp(request: Request, authorization: str | None = Header(default=None)):
        p, bad = caller(authorization)
        if bad:
            return bad
        try:
            req = json.loads(await request.body())
            rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        except (ValueError, AttributeError):
            return _rpc_err(None, -32700, "parse error")
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "serverInfo": {"name": "regengine-readonly", "version": "0.1.0"},
                    "capabilities": {"tools": {}},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "tools": [
                        {
                            "name": n,
                            "description": d,
                            "inputSchema": {
                                "type": "object",
                                "required": ["case_id"],
                                "properties": {"case_id": {"type": "string"}},
                            },
                        }
                        for n, d in MCP_TOOLS.items()
                    ]
                },
            }
        if method != "tools/call" or params.get("name") not in MCP_TOOLS:
            return _rpc_err(rid, -32601, "unknown method or tool (read-only server)")
        case_id, name = str((params.get("arguments") or {}).get("case_id", "")), params["name"]
        try:
            if not p.roles & {"analyst", "approver", "auditor", "policy_owner"}:
                raise errors.PolicyViolation("no role")
            st = port.status(case_id)
            if name == "get_case":
                out = {k: st.get(k) for k in ("stage", "circular_id", "status", "risk_tier", "rule")}
            elif name == "get_obligations":
                obs = registry.get_obligations(st.get("obligation_ids", []))
                show = bool(p.roles & {"analyst", "approver", "policy_owner"})
                out = [
                    {
                        "id": o.id,
                        "clause_id": o.clause_id,
                        "modality": o.modality,
                        "automatable": o.automatable,
                        "span": o.span_text if show and readable(f"obligation:{o.id}") else None,
                    }
                    for o in obs
                ]
            elif name == "get_impact":
                out = impact(case_id, p)
            else:
                out = registry.lineage(RuleRef(**st["rule"])).model_dump(mode="json") if st.get("rule") else None
        except (errors.NotFound, errors.PolicyViolation, errors.SchemaFailure) as e:
            return _rpc_err(rid, -32000, f"{type(e).__name__}: {str(e)[:200]}")
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps(out)}]}}

    return app
