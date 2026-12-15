#!/usr/bin/env bash
# Run the fast suite WITH the database tests against the compose Postgres (`make up` first).
# Uses a separate database, `regengine_test`: the tests create and drop schemas and run a backup/restore drill, so they
# never touch the database the application uses. The password is read from the running container, never from a file.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-python3}"
psql_in() { docker compose exec -T postgres psql -U regengine "$@"; }
psql_in -d postgres -tAc "select 1 from pg_database where datname='regengine_test'" | grep -q 1 \
  || psql_in -d postgres -c "create database regengine_test" >/dev/null
psql_in -d regengine_test -c "create extension if not exists vector" >/dev/null
PW=$(docker compose exec -T postgres printenv POSTGRES_PASSWORD | tr -d '\r\n')
DATABASE_URL="postgresql+psycopg://regengine:${PW}@localhost:5432/regengine_test" REGENGINE_REQUIRE_DB=1 \
  "$PY" -m pytest -m "not slow" -q "$@"
