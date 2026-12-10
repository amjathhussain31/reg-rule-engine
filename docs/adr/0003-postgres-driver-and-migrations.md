# ADR 0003: PostgreSQL driver and schema migrations

- Status: Proposed (2026-12-10, waiting for the owner's "approved")
- Relates to: Master Context section 3 D6 (PostgreSQL + pgvector, approved), section 12 and section 19 (name Alembic,
  "forward-only", as planned but never approved as a dependency)

## Context
P1.2 turns the section 12 tables into real SQL, P1.3 builds the Postgres `Registry`, P1.5 the hash-chained audit log.
D6 fixes the database, not how Python talks to it or how the schema changes over time. We need:
- a **driver** that works from sync code (Temporal activities run in a thread pool) and, later, async FastAPI code;
- a **migration tool**: forward-only, reviewable by a DBA before production ("verified backup before production
  migration", section 19), able to run raw SQL because the schema relies on things an ORM does not model: triggers
  that make rule versions and audit rows immutable (invariants 3, 6), constraints on hashes and labels, row-level
  security later, and the `vector` extension.
Pydantic (P1.1) is the source of truth for object shapes, so we do not want a second model layer (an ORM).

## Spike (2026-12-10, scratch venv outside the repo, Python 3.12.3, PostgreSQL 16.15, pgvector 0.6.0)
Installed `alembic` 1.20.1 and `psycopg[binary,pool]` 3.3.10 (psycopg-pool 3.3.4). Alembic pulls in SQLAlchemy 2.1.10,
Mako 1.4.3, MarkupSafe 3.0.4 and typing-extensions. Two raw-SQL migrations, no ORM, no autogenerate:
- `0001` created a table with a CHECK on the hash format, a `BEFORE UPDATE OR DELETE` trigger and a `vector(3)`
  column: applied. An `UPDATE` and a `DELETE` on that table were then **rejected by the trigger**
  ("not allowed (append-only)").
- `0002` ran `CREATE TABLE half_done` and then `SELECT 1/0`: it failed, and afterwards `half_done` was **absent** and
  `alembic_version` still said `0001`. That holds with `transaction_per_migration=True` because PostgreSQL DDL is
  transactional.
- `alembic upgrade 0001:0002 --sql` printed a complete `BEGIN; ... UPDATE alembic_version ...; COMMIT;` script: usable
  for DBA review without database access.
- **Finding:** `CREATE EXTENSION vector` failed for the application role ("Must be superuser"): pgvector is not a
  trusted extension. The extension must be created by provisioning (setup script, compose init, or a DBA), and the
  migration should only check it is present. After creating it as superuser, the rest worked.
Not tested: Docker images (no Docker), psycopg against the compose `pgvector/pgvector:1.0.0-pg16` server, the
`psycopg[c]` build, async use.

## Options
| | A. psycopg 3 + Alembic (raw SQL) | B. asyncpg + Alembic | C. psycopg 3 + own SQL runner | D. psycopg 3 + yoyo-migrations | E. External tool (dbmate, goose, Atlas, Flyway) |
|---|---|---|---|---|---|
| What | Official PostgreSQL driver for Python, sync and async; Alembic only as migration runner | Async-only driver | Numbered `.sql` files, `schema_migrations` table with checksums, advisory lock, about 80 lines | Small Python migration tool | Separate binary or JVM tool |
| Licence | psycopg: LGPL-3.0; Alembic: MIT; SQLAlchemy (Alembic dependency): MIT (read on official pages; package metadata in the spike showed no licence field) | asyncpg Apache-2.0; Alembic MIT | psycopg LGPL-3.0; own code | yoyo Apache-2.0 (from PyPI only) | varies, new toolchain to verify |
| Maintenance | Both active; spike installed 2026 releases. Release dates not verified (docs sites unreachable from this VM) | Active, but Alembic still needs a sync or wrapped engine | Ours to maintain | Single maintainer, last release 9.0.0 on 2024-08-10, psycopg 3 support unverified | Active, not Python |
| Invariant fit | Raw SQL triggers/constraints proven in the spike; forward-only by simply never writing `downgrade` | Same, plus extra glue | Same | Same | Same |
| Security | LGPL needs a ledger entry only; no network service; DB password via env | Same | Fewer third-party deps | Small project, little review | New binary in the supply chain |
| Effort | Low: pattern proven in the spike | Medium: sync/async mismatch with Temporal | Medium: we write and test the runner | Low-medium, unverified | Medium: another toolchain in CI and the image |
| Lock-in | Low: migrations are plain SQL strings, an exit to any runner is mechanical | Low | None | Low | Low |

Rejected early: asyncpg (B) because Temporal activities here are synchronous and psycopg 3 covers both modes; external
Go/JVM tools (E) because they add a non-Python toolchain for a one-person team.

## Recommendation
**A. psycopg 3 + Alembic, migrations written as raw SQL (`op.execute`), no SQLAlchemy ORM and no autogenerate.**
- Matches the spec text (Alembic, forward-only) and our needs (triggers, extension checks, offline `--sql` output).
- Pydantic stays the only model layer. SQLAlchemy is present only because Alembic requires it, and is used only as
  its connection layer (`postgresql+psycopg://`).
- Rules for the migrations, to be enforced by a test: forward-only (no `downgrade`); one transaction per migration
  (`transaction_per_migration=True`); the `vector` extension is created by provisioning and a migration only asserts
  it exists; a migration that fails must leave schema and `alembic_version` unchanged (the spike's `0002` case becomes
  a test); the migration test runs against the local PostgreSQL in the web VM and against the compose image later.
- Dependencies to add in `pyproject.toml` (floor versions as installed in the spike, to be pinned when the lock-file
  item is done): `alembic`, `psycopg[binary,pool]`. Transitive: SQLAlchemy, Mako, MarkupSafe, typing-extensions,
  psycopg-pool, psycopg-binary. Production images should consider `psycopg[c]` against the system libpq instead of the
  bundled binary; decide at P7/P10.

Trade-offs accepted: about six new transitive packages (the supply-chain job runs `pip-audit`, so they are audited);
psycopg is LGPL (weak copyleft; we only import it, and we record it in `docs/LICENSES.md`); SQLAlchemy is carried only
for Alembic; Option C would avoid both at the price of maintaining a runner the spec did not ask for.

## Consequences if accepted
- Set this ADR to Accepted; add `alembic` and `psycopg[binary,pool]` to `pyproject.toml`; add rows to
  `docs/LICENSES.md` (psycopg LGPL-3.0, Alembic MIT, SQLAlchemy MIT, Mako MIT, MarkupSafe BSD-3, psycopg-pool LGPL-3.0:
  licences to be re-read from the official pages before the ledger entry is written).
- New `migrations/` directory (Alembic env, versions) and a `services/registry/db` access module; a plan for P1.2
  (tables, constraints, triggers, tests) will be shown for approval before any code, as `CLAUDE.md` requires.
- The environment setup script (and later compose) must create the `vector` extension as superuser: the lines are
  already in the PROGRESS "Waiting on the owner" item.
- Tests that need PostgreSQL skip with a clear message when `DATABASE_URL` is unset or unreachable, and CI needs a
  Postgres service container added to `ci.yml` (not run until pushed).
- Does not decide: connection pooling settings, row-level security, or the pgvector index type (P4.4).
