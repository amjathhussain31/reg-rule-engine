"""Internal REST API (P6.2, spec 13.1 subset). Bearer service/user tokens map to a subject and roles (OIDC arrives in
P7.2: the same role checks then read the token's claims). Every POST needs an `Idempotency-Key`; a repeat returns the
first answer. Responses carry ids, hashes and verdicts; obligation spans are returned only to roles allowed to see the
circular's text. For authenticated HUMAN roles the impact report is served even when RESTRICTED (reviewers need it to
decide) but its masked sample alerts are withheld; nothing derived from RESTRICTED data is served to models or external
agents (the edge refuses it). An unknown label counts as RESTRICTED.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from services.agents.mapper import mapping_id
from services.contracts import errors
from services.contracts.models import Decision, RuleRef
from services.registry.labels import Label

MAX_UPLOAD = 10 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


from .auth import Principal, StaticTokens  # noqa: E402  (Principal re-exported for callers)
from .grants import MemoryGrants  # noqa: E402
from .limits import limits_grid  # noqa: E402
from .outcomes import outcome  # noqa: E402


def _digest(body) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def _err(status: int, code: str, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": msg}})


_STATUS = {errors.NotFound: 404, errors.Conflict: 409, errors.PolicyViolation: 403, errors.SchemaFailure: 400}


def create_app(*, port, registry, audit, upload_root: Path, gates,
               users: dict[str, tuple[str, list[str]]] | None = None,
               authenticate=None, approvals=None, rollouts=None, rollout_plan=None,
               console_dir: Path | None = None, grant_store=None) -> FastAPI:
    """`authenticate`: bearer -> Principal | None (P7.2: `OidcAuthenticator` for Keycloak); `users` is the static
    shortcut for tests (sha256(token) -> (subject, roles)). `approvals`: P6.4 approval service.
    `rollouts`: a control with status/signal and, for a real rollout, start (Temporal or in-process). `rollout_plan`
    is SERVER configuration (stages, dwell times): a caller can never shorten the monitoring window.
    `gates` is REQUIRED (P9.2 S5): the Rego maker-checker decides every decision, and when OPA cannot be reached the
    decision is refused (fail closed), never waved through."""
    if gates is None or not hasattr(gates, "maker_checker"):
        raise ValueError("gates (OpaGates) are required: the OPA maker-checker check is mandatory")
    if authenticate is None:
        if users is None:
            raise ValueError("an authenticator (OIDC) or static users are required")
        authenticate = StaticTokens(users)
    app = FastAPI(title="Regulatory Rule Engine API", version="0.1.0")

    @app.middleware("http")
    async def _body_cap(request, call_next):   # P9.2 review M4: refuse oversized bodies before they are read
        n = request.headers.get("content-length", "0")
        if not n.isdigit() or int(n) > (MAX_UPLOAD * 4 // 3 + 4096):
            err = {"error": {"code": "too_large", "message": "request too large"}}
            return JSONResponse(status_code=413, content=err)
        return await call_next(request)
    seen: dict[tuple[str, str], tuple[str, int, dict]] = {}   # bounded below
    grants = grant_store or MemoryGrants()   # case id -> approval REFERENCES (token:<uuid>), never signed tokens

    def _remember(case_id: str, **kw) -> None:
        grants.remember(case_id, **kw)

    def _audit(p: Principal, case_id: str, action: str, obj: str, **detail) -> None:
        from datetime import UTC, datetime

        from services.contracts.models import AuditEvent
        audit.append(AuditEvent(ts=datetime.now(UTC), actor=p.subject, actor_role=sorted(p.roles)[0], case_id=case_id,
                                action=action, object_ref=obj, detail=detail))
    upload_root = Path(upload_root)

    def who(authorization: str | None) -> Principal | None:
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        token = authorization[7:].strip()
        return authenticate(token) if 0 < len(token) <= 8192 else None

    def guard(p: Principal | None, *roles: str) -> JSONResponse | None:
        if p is None:
            return _err(401, "unauthenticated", "missing or invalid bearer token")
        if not p.roles & set(roles):
            return _err(403, "forbidden", f"needs one of the roles {sorted(roles)}")
        return None

    def mapped(e: Exception) -> JSONResponse:
        for cls, code in _STATUS.items():
            if isinstance(e, cls):
                return _err(code, cls.__name__, str(e)[:300])
        raise e

    def idempotent(p: Principal, key: str | None, fn, fingerprint: str = ""):
        if not key or not _ID.match(key):
            return _err(400, "idempotency_key_required", "POST needs an Idempotency-Key header (1-64 safe chars)")
        if (p.subject, key) in seen:
            fp, code, body = seen[(p.subject, key)]
            if fp != fingerprint:   # same key, other endpoint or body: never answer with another request's result
                return _err(422, "idempotency_key_reused", "this Idempotency-Key was used for a different request")
            return JSONResponse(status_code=code, content=body)
        try:
            code, body = fn()
        except Exception as e:  # noqa: BLE001 - mapped to the error taxonomy, else re-raised
            return mapped(e)
        if len(seen) >= 10_000:   # simple bound: drop the oldest entry (in memory; persist it before scaling out)
            seen.pop(next(iter(seen)))
        seen[(p.subject, key)] = (fingerprint, code, body)
        return JSONResponse(status_code=code, content=body)

    def readable(artifact: str) -> bool:
        try:
            return registry.label_of(artifact) < Label.RESTRICTED
        except errors.NotFound:
            return False   # unknown label: fail closed (P9.2 review L1)

    @app.post("/circulars")
    async def submit(request: Request, authorization: str | None = Header(default=None),
                     idempotency_key: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "analyst")) is not None:
            return g
        body = await request.json()

        def run():
            cid, case_id = str(body.get("circular_id", "")), str(body.get("case_id", ""))
            if not (_ID.match(cid) and _ID.match(case_id)):
                raise errors.SchemaFailure("circular_id and case_id must be 1-64 safe characters")
            try:
                data = base64.b64decode(str(body.get("content_b64", "")), validate=True)
            except ValueError:
                raise errors.SchemaFailure("content_b64 is not base64") from None
            if not data or len(data) > MAX_UPLOAD:
                raise errors.SchemaFailure("document is empty or larger than 10 MB")
            name = "uploads/" + hashlib.sha256(data).hexdigest() + (".pdf" if data.startswith(b"%PDF-") else ".txt")
            (upload_root / "uploads").mkdir(parents=True, exist_ok=True)
            (upload_root / name).write_bytes(data)
            port.start(case_id, cid, p.subject, name)
            return 202, {"case_id": case_id, "status": port.status(case_id)["stage"]}
        return idempotent(p, idempotency_key, run, "submit:" + _digest(body))

    @app.get("/me")
    async def me(authorization: str | None = Header(default=None)):
        """Who the API thinks you are: the roles that COUNT in this session (an approver without a one-time code in
        this session shows as inactive), shown in the console's profile."""
        p = who(authorization)
        if p is None:
            return _err(401, "unauthenticated", "missing or invalid bearer token")
        return {"username": getattr(p, "username", "") or None, "subject": p.subject, "roles": sorted(p.roles),
                "inactive_roles": sorted(getattr(p, "inactive", frozenset())), "mfa": p.mfa}

    @app.get("/cases")
    async def cases(authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "analyst", "approver", "auditor")) is not None:
            return g
        return {"cases": port.list() if hasattr(port, "list") else []}

    @app.get("/cases/{case_id}/pack")
    async def pack(case_id: str, authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "approver", "auditor")) is not None:
            return g
        try:
            pk = registry.get_approval_pack(port.status(case_id)["pack_id"])
        except KeyError:
            return _err(404, "NotFound", "no evidence pack for this case yet")
        except Exception as e:  # noqa: BLE001
            return mapped(e)
        return pk.model_dump(mode="json")

    @app.get("/cases/{case_id}/rollout")
    async def rollout_status(case_id: str, authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "approver", "auditor")) is not None:
            return g
        try:
            if rollouts is None:
                raise errors.NotFound("rollout control is not configured")
            return rollouts.status(case_id)
        except Exception as e:  # noqa: BLE001
            return mapped(e)

    @app.post("/cases/{case_id}/rollout/{action}")
    async def rollout_action(case_id: str, action: str, authorization: str | None = Header(default=None),
                             idempotency_key: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "approver")) is not None:     # halt, rollback and resume are human decisions
            return g

        def run():
            if rollouts is None:
                raise errors.NotFound("rollout control is not configured")
            out = rollouts.signal(case_id, action)
            from datetime import UTC, datetime

            from services.contracts.models import AuditEvent
            audit.append(AuditEvent(ts=datetime.now(UTC), actor=p.subject, actor_role=sorted(p.roles)[0],
                                    case_id=case_id, action=f"stage.rollout_{action}_requested",
                                    object_ref=f"case:{case_id}", detail={"action": action}))
            return 200, out
        return idempotent(p, idempotency_key, run, f"rollout:{case_id}:{action}")

    @app.get("/cases/{case_id}")
    async def case(case_id: str, authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "analyst", "approver", "auditor")) is not None:
            return g
        try:
            st = port.status(case_id)
        except Exception as e:  # noqa: BLE001
            return mapped(e)
        out = {k: st.get(k) for k in ("stage", "rule_hash", "circular_id", "status", "parent_ref", "applicability",
                                      "impact_id", "pack_id", "risk_tier")}
        if st.get("rule"):
            out["rule"] = st["rule"]
            out["lineage"] = registry.lineage(RuleRef(**st["rule"])).model_dump(mode="json")
        return out

    @app.get("/cases/{case_id}/rule")
    async def rule_source(case_id: str, authorization: str | None = Header(default=None)):
        """The drafted rule, the clause it came from and the quoted obligation text, for the console's approval screen
        and clause view. The clause text follows the same label and role rules as the obligations list."""
        p = who(authorization)
        if (g := guard(p, "analyst", "approver", "auditor")) is not None:
            return g
        try:
            st = port.status(case_id)
            if not st.get("rule"):
                return _err(404, "NotFound", "no rule drafted for this case")
            body = registry.get_rule_version(RuleRef(**st["rule"]))
            ob_id = (body.get("provenance") or {}).get("obligation")
            ob = registry.get_obligations([ob_id])[0] if ob_id else None
            clause = None
            previous = None
            try:   # the version this one replaces, for the side-by-side diff (a new rule has none)
                d = registry.get_approval_pack(st["pack_id"]).diff if st.get("pack_id") else None
                if d is not None:
                    previous = registry.get_rule_version(d.before)
            except Exception:  # noqa: BLE001  (no pack yet, or the old version is gone: show the new rule alone)
                previous = None
            show_text = ob is not None and readable(f"obligation:{ob.id}") and p.roles != frozenset({"auditor"})
            if ob is not None:
                c = registry.get_clause(ob.clause_id)
                clause = {"id": c.id, "page": c.page, "path": c.path, "circular_id": c.circular_id,
                          "text": c.text if show_text else None}
        except Exception as e:  # noqa: BLE001
            return mapped(e)
        return {"rule": {"id": body.get("id"), "version": body.get("version"), "when": body.get("when"),
                         "action": body.get("action"), "rationale": body.get("rationale"),
                         "rule_hash": st["rule"].get("rule_hash")},
                "full": body, "previous": previous,
                "obligation_id": ob_id, "clause": clause,
                "span": ob.span_text if ob is not None and show_text else None}

    @app.get("/cases/{case_id}/limits")
    async def limits(case_id: str, authorization: str | None = Header(default=None)):
        """What the drafted rule does just below, on and just above each of its limits (made-up records, real
        evaluator). Shows rule behaviour only, never circular text."""
        p = who(authorization)
        if (g := guard(p, "analyst", "approver", "auditor")) is not None:
            return g
        try:
            st = port.status(case_id)
            if not st.get("rule"):
                return _err(404, "NotFound", "no rule drafted for this case")
            return limits_grid(registry.get_rule_version(RuleRef(**st["rule"])))
        except Exception as e:  # noqa: BLE001
            return mapped(e)

    @app.get("/cases/{case_id}/obligations")
    async def obligations(case_id: str, authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "analyst", "approver", "policy_owner")) is not None:
            return g
        try:
            st = port.status(case_id)
            ids = st.get("obligation_ids", [])
            obs = registry.get_obligations(ids) if ids else []
            rule_ob = (registry.get_rule_version(RuleRef(**st["rule"])).get("provenance") or {}).get("obligation") \
                if st.get("rule") else None
        except Exception as e:  # noqa: BLE001
            return mapped(e)
        verdict = (st.get("applicability") or {}).get("verdict") if isinstance(st.get("applicability"), dict) \
            else st.get("applicability")
        rows = []
        for o in obs:
            try:
                m = registry.get_mappings([mapping_id(o, "v1")])[0]
            except Exception:  # noqa: BLE001  (no mapping stored for this obligation yet)
                m = None
            rows.append({"id": o.id, "clause_id": o.clause_id, "modality": o.modality, "actor": o.actor,
                         "automatable": o.automatable, "span_hash": o.span_hash,
                         "span": o.span_text if readable(f"obligation:{o.id}") else None,
                         **outcome(o, m, rule_ob, (st.get("rule") or {}).get("rule_id"), verdict)})
        return {"obligations": rows}

    @app.get("/rules/{rule_id}/versions/{version}/impact")
    async def impact(rule_id: str, version: int, case_id: str, authorization: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "approver", "auditor")) is not None:
            return g
        try:
            st = port.status(case_id)
            ref = st.get("rule") or {}
            if (ref.get("rule_id"), ref.get("version")) != (rule_id, version):
                raise errors.NotFound("no such rule version in this case")
            rep = registry.get_impact_report(st["impact_id"])
        except Exception as e:  # noqa: BLE001
            return mapped(e)
        data = rep.model_dump(mode="json")
        if not readable(rep.id):
            data["top_new_alerts"] = []  # samples stay out when the report is RESTRICTED (real data)
        return data

    @app.post("/rules/{rule_id}/versions/{version}/decision")
    async def decide(rule_id: str, version: int, request: Request, authorization: str | None = Header(default=None),
                     idempotency_key: str | None = Header(default=None)):
        p = who(authorization)
        if (g := guard(p, "approver")) is not None:
            return g
        body = await request.json()

        def run():
            case_id = str(body.get("case_id", ""))
            st = port.status(case_id)
            ref = RuleRef(**st["rule"]) if st.get("rule") else None
            if ref is None or (ref.rule_id, ref.version) != (rule_id, version):
                raise errors.NotFound("no such rule version awaiting a decision in this case")
            try:
                d = Decision(approver=p.subject, decision=body.get("decision"), rule_hash=str(body.get("rule_hash")),
                             comment=str(body.get("comment", ""))[:2000])
            except ValueError:
                raise errors.SchemaFailure("decision must be approve, reject or changes; rule_hash a sha256") from None
            from services.contracts.registry_support import identity  # the same Rego policy that CI tests decides
            case = registry.get_case(case_id)                           # here (P7.1); an OPA error is a denial
            ok, why = gates.maker_checker(
                {"requested_by": identity(case.requested_by), "author": identity(case.author)},
                {"id": identity(p.subject), "roles": sorted(p.roles)}, d.decision)
            if not ok:
                raise errors.PolicyViolation("; ".join(why) or "policy denied")
            port.check_decide(case_id, p.subject, d.rule_hash) if hasattr(port, "check_decide") else None
            approval_id = registry.record_approval(case_id, ref, d)              # author can never approve
            port.decide(case_id, p.subject, d.decision, d.rule_hash, d.comment)   # maker-checker + hash binding
            out = {"case_id": case_id, "approval_id": approval_id, "decision": d.decision}
            if d.decision == "approve" and approvals is not None:
                tok = approvals.issue(case_id, ref, d, p)
                out["approval_ref"] = tok
                _remember(case_id, publish={"approval_id": approval_id, "ref": tok, "rule_hash": d.rule_hash})
            return 200, out
        return idempotent(p, idempotency_key, run, f"decide:{rule_id}:{version}:" + _digest(body))

    @app.post("/rules/{rule_id}/versions/{version}/stage-approval")
    async def stage_approval(rule_id: str, version: int, request: Request,
                             authorization: str | None = Header(default=None),
                             idempotency_key: str | None = Header(default=None)):
        """Canary or live authority (P9.2 B2): a second look. The token is issued only after as many DISTINCT approvers
        as the OPA risk tier requires (2 for a high-risk rule); maker-checker applies again. The token reference stays
        on the server and is used by the rollout; the caller gets an acknowledgement and the reference only."""
        p = who(authorization)
        if (g := guard(p, "approver")) is not None:
            return g
        body = await request.json()

        def run():
            if approvals is None:
                raise errors.NotFound("stage approvals are not configured")
            case_id, stage = str(body.get("case_id", "")), body.get("stage")
            if stage not in ("canary", "live"):
                raise errors.SchemaFailure("stage must be canary or live")
            st = port.status(case_id)
            ref = RuleRef(**st["rule"]) if st.get("rule") else None
            if ref is None or (ref.rule_id, ref.version) != (rule_id, version):
                raise errors.NotFound("no such rule version in this case")
            if st["stage"] != "Approved":
                raise errors.Conflict(f"the case must be approved first (stage={st['stage']})")
            try:
                d = Decision(approver=p.subject, decision="approve", rule_hash=str(body.get("rule_hash")),
                             comment=str(body.get("comment", ""))[:2000])
            except ValueError:
                raise errors.SchemaFailure("rule_hash must be a sha256") from None
            if d.rule_hash != ref.rule_hash:
                raise errors.Conflict("decision references a different rule hash than the one approved")
            from services.contracts.registry_support import identity
            case = registry.get_case(case_id)
            ok, why = gates.maker_checker(
                {"requested_by": identity(case.requested_by), "author": identity(case.author)},
                {"id": identity(p.subject), "roles": sorted(p.roles)}, "approve")
            if not ok:
                raise errors.PolicyViolation("; ".join(why) or "policy denied")
            flags = body.get("acknowledged_flags") or []
            if not isinstance(flags, list):
                raise errors.SchemaFailure("acknowledged_flags must be a list")
            if flags:
                approvals.acknowledge(case_id, ref, p, [str(f) for f in flags])
            from services.rollout.activities import gate_document
            doc = gate_document(registry, approvals.approvers_of, approvals.acknowledged_of, ref.rule_hash,
                                "canary-1" if stage == "canary" else "live", ["shadow", "canary-1"], st["pack_id"])
            need = gates.prod_gate(doc).required_approvals          # fails closed to 2 when OPA cannot answer
            approval_id = registry.record_approval(case_id, ref, d)
            tok = approvals.issue_stage(case_id, ref, d, p, stage, need)
            _remember(case_id, **{stage: tok})
            _audit(p, case_id, "approval.decided", f"approval:{approval_id}", stage=stage, required=need)
            return 200, {"case_id": case_id, "stage": stage, "approval_id": approval_id, "approval_ref": tok,
                         "required_approvals": need}
        return idempotent(p, idempotency_key, run, f"stage:{rule_id}:{version}:" + _digest(body))

    @app.post("/cases/{case_id}/rollout")
    async def rollout_start(case_id: str, authorization: str | None = Header(default=None),
                            idempotency_key: str | None = Header(default=None)):
        """Publish to shadow and start the staged rollout (shadow, canary stages, live) with the approvals recorded for
        this case. The deployment zone verifies every token again; this endpoint only hands over references."""
        p = who(authorization)
        if (g := guard(p, "approver")) is not None:
            return g

        def run():
            if rollouts is None or not hasattr(rollouts, "start"):
                raise errors.NotFound("rollout start is not configured")
            st = port.status(case_id)
            g_ = grants.get(case_id)
            missing = [k for k in ("publish", "canary", "live") if k not in g_]
            if st["stage"] != "Approved" or not st.get("rule") or missing:
                raise errors.Conflict("rollout needs an approved case and approvals for publish, canary and live"
                                      + (f" (missing: {', '.join(missing)})" if missing else ""))
            ref = RuleRef(**st["rule"])
            if g_["publish"]["rule_hash"] != ref.rule_hash:
                raise errors.Conflict("approvals are for another rule hash")
            rep = registry.get_impact_report(st["impact_id"])
            spec = {"case_id": case_id, "rule": ref.model_dump(), "engine": "sandbox", "pack_id": st["pack_id"],
                    "approval_id": g_["publish"]["approval_id"], "publish_ref": g_["publish"]["ref"],
                    "stage_tokens": {"shadow": g_["canary"], "canary": g_["canary"], "live": g_["live"]},
                    "expected_rate": str(rep.fire_rate),
                    "plan": rollout_plan.model_dump(mode="json") if rollout_plan else None}
            rollouts.start(case_id, spec)
            _audit(p, case_id, "stage.rollout_started", f"case:{case_id}", engine="sandbox")
            return 202, {"case_id": case_id, "state": "starting"}
        return idempotent(p, idempotency_key, run, f"rollout-start:{case_id}")

    @app.get("/audit")
    async def audit_trail(authorization: str | None = Header(default=None), case_id: str | None = None):
        p = who(authorization)
        if (g := guard(p, "auditor")) is not None:
            return g
        rep = audit.verify()
        events = audit.recent(case_id, 500)
        return {"verified": rep.ok, "count": rep.count, "head": audit.head(),
                "events": [e.model_dump(mode="json") for e in events]}

    if console_dir is not None and Path(console_dir).is_dir():   # the built approval console (P8), same origin
        from fastapi.staticfiles import StaticFiles

        class ConsoleFiles(StaticFiles):
            """index.html names the hashed bundle; a cached copy after a rebuild points at files that no longer exist
            (blank page). Never cache the HTML; the hashed assets can be cached forever."""

            async def get_response(self, path, scope):
                resp = await super().get_response(path, scope)
                resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if path.startswith("assets/")
                                                 else "no-store")
                return resp
        app.mount("/", ConsoleFiles(directory=str(console_dir), html=True), name="console")
    return app
