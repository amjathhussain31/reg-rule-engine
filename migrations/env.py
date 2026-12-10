"""Alembic environment (ADR 0003). Migrations are raw SQL, forward-only, one transaction per migration.

DATABASE_URL (postgresql+psycopg://...) comes from the environment, never from a file. REGENGINE_SCHEMA optionally
selects a schema (used by the tests); the `vector` extension must already exist, created by provisioning.
"""
import os
import re

from alembic import context
from sqlalchemy import create_engine

schema = os.environ.get("REGENGINE_SCHEMA")
if schema and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
    raise SystemExit(f"invalid REGENGINE_SCHEMA {schema!r}")

if context.is_offline_mode():
    url = os.environ.get("DATABASE_URL", "postgresql+psycopg://")
    context.configure(url=url, literal_binds=True, dialect_opts={"paramstyle": "named"}, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    args = {"options": f"-csearch_path={schema},public"} if schema else {}
    engine = create_engine(url, connect_args=args)  # SQLAlchemy is only Alembic's connection layer
    with engine.connect() as conn:
        context.configure(connection=conn, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()
