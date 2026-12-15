"""Item 5 on real PostgreSQL: the exporter's queries against a migrated schema, with a real audit chain."""
import re
from datetime import UTC, datetime

import psycopg
import pytest

from services.contracts.models import AuditEvent
from services.observability.exporter import Collector, create_app
from services.observability.prom import render
from services.registry.audit_pg import PostgresAuditLog


@pytest.fixture
def col(db, pg_url, schema):
    log = PostgresAuditLog(pg_url, schema=schema)
    c = Collector(pg_url, verify_ttl=0, schema=schema)
    c.audit = log
    yield c, log
    log.close()


def value(text, name, labels=""):
    m = re.search(rf"^{name}{re.escape(labels)} (\S+)$", text, re.M)
    return float(m.group(1)) if m else None


def event(case, action, **detail):
    return AuditEvent(ts=datetime.now(UTC), actor="svc:test", actor_role="deployment", case_id=case, action=action,
                      object_ref=f"deployment:{case}", detail=detail)


def test_empty_database_is_healthy_and_zero(col):
    c, _ = col
    t = render(c.families())
    assert value(t, "regengine_exporter_up") == 1 and value(t, "regengine_audit_chain_verified") == 1
    assert value(t, "regengine_cases_pending_approval") == 0
    assert value(t, "regengine_rollouts_in_state", '{state="halted"}') == 0


def test_halted_rolled_back_and_unverified_rollouts_are_counted_by_latest_event(col):
    c, log = col
    log.append(event("c1", "deploy.activated"))
    log.append(event("c1", "deploy.halted", stage="canary-1", breaches_count=1))
    log.append(event("c1", "deploy.rolled_back", stage="canary-1"))          # c1: latest = rolled_back
    log.append(event("c2", "deploy.halted", stage="live", rollback_verified=False))   # c2: unverified halt
    log.append(event("c3", "deploy.activated"))                               # c3: healthy
    t = render(c.families())
    assert value(t, "regengine_rollouts_in_state", '{state="rolled_back"}') == 1
    assert value(t, "regengine_rollouts_in_state", '{state="halted"}') == 1
    assert value(t, "regengine_rollouts_rollback_unverified") == 1
    assert value(t, "regengine_audit_events") == 5 and value(t, "regengine_audit_chain_verified") == 1


def test_a_tampered_chain_reads_as_zero(col, pg_url, schema):
    c, log = col
    log.append(event("c1", "deploy.activated"))
    log.append(event("c1", "deploy.halted", stage="live"))
    with psycopg.connect(pg_url, autocommit=True) as conn:                    # the OWNER bypasses the trigger
        conn.execute(f"SET search_path={schema},public")
        conn.execute("ALTER TABLE audit_event DISABLE TRIGGER USER")
        conn.execute("UPDATE audit_event SET actor = 'someone-else' WHERE seq = (SELECT min(seq) FROM audit_event)")
        conn.execute("ALTER TABLE audit_event ENABLE TRIGGER USER")
    assert value(render(c.families()), "regengine_audit_chain_verified") == 0


def test_app_serves_the_same_text(col):
    from fastapi.testclient import TestClient
    c, _ = col
    assert "regengine_exporter_up 1" in TestClient(create_app(c)).get("/metrics").text
