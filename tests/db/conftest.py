"""Fixtures for the PostgreSQL schema tests (P1.2).

The tests need a reachable PostgreSQL with the `vector` extension already created (provisioning does that, never a
migration: ADR 0003). Set `DATABASE_URL`, e.g. `postgresql+psycopg://regengine:...@localhost/regengine`. Without it
(or when the server is unreachable) the DB tests skip with a clear message; the static tests still run.

Each test gets its own throwaway schema (`REGENGINE_SCHEMA`), so the application role needs no CREATE DATABASE right.
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]
# tools/mutation_check_schema.py points this at a temporary copy, so the real migrations are never edited.
MIGRATIONS = Path(os.environ.get("REGENGINE_MIGRATIONS_DIR") or ROOT / "migrations")
H1 = "sha256:" + "a" * 64
H2 = "sha256:" + "b" * 64


def _unavailable(reason: str):
    """Skip, unless REGENGINE_REQUIRE_DB=1 (set in CI): there a missing database must fail, not pass silently."""
    if os.environ.get("REGENGINE_REQUIRE_DB") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def _plain_url() -> str | None:
    url = os.environ.get("DATABASE_URL")
    return re.sub(r"^postgresql\+psycopg", "postgresql", url) if url else None


def alembic_config(script_location: Path | None = None) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(script_location or MIGRATIONS))
    return cfg


@pytest.fixture
def pg_url() -> str:
    url = _plain_url()
    if not url:
        _unavailable("DATABASE_URL is not set: PostgreSQL schema tests skipped (see tests/db/conftest.py)")
    return url


@pytest.fixture
def schema(pg_url, monkeypatch):
    """A fresh, empty schema; dropped afterwards. Skips if the server is unreachable or lacks `vector`."""
    import psycopg

    name = "t_" + uuid.uuid4().hex[:12]
    try:
        admin = psycopg.connect(pg_url, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as e:
        _unavailable(f"PostgreSQL not reachable: {e}")
    with admin:
        have_vector = admin.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
        if not have_vector:
            _unavailable("extension 'vector' is not installed in this database (created by provisioning, ADR 0003)")
        # the runtime role is created by provisioning, never by a migration (migration 0006 only grants to it)
        admin.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'regengine_runtime') THEN "
                      "CREATE ROLE regengine_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS; "
                      "END IF; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        admin.execute(f'CREATE SCHEMA "{name}"')
        monkeypatch.setenv("DATABASE_URL", os.environ["DATABASE_URL"])
        monkeypatch.setenv("REGENGINE_SCHEMA", name)
        try:
            yield name
        finally:
            admin.execute("SET lock_timeout = '10s'")  # a leaked open transaction must fail the test, not hang it
            admin.execute(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture
def db(schema, pg_url):
    """Connection (autocommit) inside the migrated schema."""
    import psycopg
    from alembic import command

    command.upgrade(alembic_config(), "head")
    with psycopg.connect(pg_url, autocommit=True, options=f"-csearch_path={schema},public") as conn:
        yield conn
