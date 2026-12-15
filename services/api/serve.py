"""ASGI entrypoint of the API: `uvicorn services.api.serve:app`. Everything comes from the environment; nothing is
read from a file the repository ships.

    DATABASE_URL        registry + audit log (Postgres)
    TEMPORAL_ADDRESS    where `CaseWorkflow` runs (default localhost:7233)
    OPA_URL             the OPA server that decides maker-checker and the production gates (fails closed)
    UPLOAD_ROOT         where submitted circulars are stored; the case workers read the same folder
    CONSOLE_DIR         built console (optional)
    AUTH_MODE           `oidc` (Keycloak: OIDC_ISSUER, OIDC_AUDIENCE, OIDC_JWKS_URL) or `dev-tokens`
                        (DEV_TOKENS_FILE: bearer tokens for local development only; refuses to start without
                        ALLOW_DEV_TOKENS=1 so it can never be on by accident)
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from pathlib import Path

from services.governance.gates import OpaGates
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry

from .app import create_app
from .auth import OidcAuthenticator
from .ports import TemporalPort


def _jwks_fetcher(url: str):
    def fetch() -> dict:
        with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310 - operator-configured IdP URL
            return json.load(r)
    return fetch


def build(env=os.environ):
    url = env["DATABASE_URL"]
    kw: dict = {}
    mode = env.get("AUTH_MODE", "oidc")
    if mode == "oidc":
        kw["authenticate"] = OidcAuthenticator(env["OIDC_ISSUER"], env["OIDC_AUDIENCE"],
                                               _jwks_fetcher(env["OIDC_JWKS_URL"]))
    elif mode == "dev-tokens":
        if env.get("ALLOW_DEV_TOKENS") != "1":
            raise SystemExit("AUTH_MODE=dev-tokens needs ALLOW_DEV_TOKENS=1 (local development only)")
        doc = json.loads(Path(env["DEV_TOKENS_FILE"]).read_text())["tokens"]
        kw["users"] = {hashlib.sha256(t.encode()).hexdigest(): (v[0], list(v[1])) for t, v in doc.items()}
    else:
        raise SystemExit(f"unknown AUTH_MODE {mode!r}")
    console = env.get("CONSOLE_DIR")
    return create_app(
        port=TemporalPort.connect(env.get("TEMPORAL_ADDRESS", "localhost:7233"),
                                  env.get("TEMPORAL_NAMESPACE", "default")),
        registry=PostgresRegistry(url), audit=PostgresAuditLog(url), upload_root=Path(env["UPLOAD_ROOT"]),
        gates=OpaGates(url=env["OPA_URL"]), console_dir=Path(console) if console else None, **kw)


app = build()
