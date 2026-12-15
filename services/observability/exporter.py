"""Platform exporter: reads Postgres (read-only queries) and serves Prometheus metrics for the alerts in
`deploy/compose/prometheus/alerts.yml`.   uvicorn services.observability.exporter:app   (env: DATABASE_URL)

regengine_audit_chain_verified              1 when the whole hash chain verifies (cached 60 s; 0 = broken)
regengine_audit_events                      events in the chain
regengine_rollouts_in_state{state}          rollouts whose latest rollout event is halted / rolled_back
regengine_rollouts_rollback_unverified      halted rollouts whose rollback was NOT confirmed
regengine_cases_pending_approval            cases with an approval pack and no decision yet
regengine_cases_pending_approval_oldest_age_seconds   age of the oldest (since the case was created)
regengine_backtest_guardrail_flags          guardrail flags on packs still awaiting a decision
regengine_exporter_up / _scrape_errors      exporter health: a failing query reports an error, never a made-up zero
"""
from __future__ import annotations

import os
import time

import psycopg
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from services.observability.prom import render
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import _plain_conninfo

_ROLLOUT_SQL = """
WITH last AS (
  SELECT DISTINCT ON (case_id) case_id, action, detail
  FROM audit_event
  WHERE case_id IS NOT NULL
    AND action IN ('deploy.published', 'deploy.activated', 'deploy.halted', 'deploy.rolled_back')
  ORDER BY case_id, seq DESC)
SELECT count(*) FILTER (WHERE action = 'deploy.halted'),
       count(*) FILTER (WHERE action = 'deploy.rolled_back'),
       count(*) FILTER (WHERE action = 'deploy.halted' AND detail->>'rollback_verified' = 'false')
FROM last"""
_PENDING_SQL = """
SELECT count(*), COALESCE(EXTRACT(EPOCH FROM now() - min(c.created_at)), 0),
       COALESCE(sum(jsonb_array_length(COALESCE(p.body->'guardrail_flags', '[]'::jsonb))), 0)
FROM approval_pack p JOIN case_record c USING (case_id)
WHERE NOT EXISTS (SELECT 1 FROM approval a WHERE a.case_id = p.case_id AND a.rule_hash = p.rule_hash)"""


class Collector:
    def __init__(self, url: str, verify_ttl: float = 60.0, schema: str | None = None):
        self.url, self.verify_ttl = _plain_conninfo(url), verify_ttl
        self.options = "-cstatement_timeout=10000" + (f" -csearch_path={schema},public" if schema else "")
        self.audit = PostgresAuditLog(url, schema=schema)
        self._chain: tuple[float, int, int] | None = None   # (checked at, ok, count)
        self.errors = 0

    def chain(self) -> tuple[int, int]:
        now = time.monotonic()
        if self._chain is None or now - self._chain[0] > self.verify_ttl:
            rep = self.audit.verify()
            self._chain = (now, 1 if rep.ok else 0, rep.count)
        return self._chain[1], self._chain[2]

    def families(self):
        fams, up = [], 1
        try:
            ok, n = self.chain()
            fams += [("regengine_audit_chain_verified", "gauge", "1 when the audit hash chain verifies", [({}, ok)]),
                     ("regengine_audit_events", "gauge", "events in the audit chain", [({}, n)])]
            with psycopg.connect(self.url, connect_timeout=5, options=self.options) as c:
                halted, rolled, unverified = c.execute(_ROLLOUT_SQL).fetchone()
                pending, oldest, flags = c.execute(_PENDING_SQL).fetchone()
            fams += [
                ("regengine_rollouts_in_state", "gauge", "rollouts by latest rollout event",
                 [({"state": "halted"}, halted), ({"state": "rolled_back"}, rolled)]),
                ("regengine_rollouts_rollback_unverified", "gauge", "halted rollouts with an unconfirmed rollback",
                 [({}, unverified)]),
                ("regengine_cases_pending_approval", "gauge", "cases waiting for a decision", [({}, pending)]),
                ("regengine_cases_pending_approval_oldest_age_seconds", "gauge", "age of the oldest waiting case",
                 [({}, int(oldest))]),
                ("regengine_backtest_guardrail_flags", "gauge", "guardrail flags on packs awaiting a decision",
                 [({}, int(flags))])]
        except Exception:  # noqa: BLE001 - report the failure as a metric; never echo the cause (it may carry the URL)
            self.errors += 1
            up = 0
        fams += [("regengine_exporter_up", "gauge", "1 when the last scrape could read the database", [({}, up)]),
                 ("regengine_exporter_scrape_errors_total", "counter", "failed scrapes", [({}, self.errors)])]
        return fams


def create_app(collector) -> FastAPI:
    app = FastAPI(title="Platform exporter")

    @app.get("/metrics")
    def metrics():
        return PlainTextResponse(render(collector.families()), media_type="text/plain; version=0.0.4")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}
    return app


def _build():
    return create_app(Collector(os.environ["DATABASE_URL"]))


app = _build() if os.environ.get("DATABASE_URL") else None
