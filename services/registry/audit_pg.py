"""PostgreSQL hash-chained `AuditLog` (P1.5). See `audit_chain` for the scheme and its limits."""
from __future__ import annotations

import re

import psycopg
from psycopg import errors as pgerr
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from services.contracts import errors
from services.contracts.models import AuditEvent
from services.registry.audit_chain import ChainRow, VerifyReport, chain_hash, event_payload, verify_rows
from services.registry.postgres import _configure, _plain_conninfo

_SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '|audit_chain', 0))"


class PostgresAuditLog:
    def __init__(self, conninfo: str, *, schema: str | None = None, max_size: int = 2,
                 role: str | None = None) -> None:
        conninfo = _plain_conninfo(conninfo)
        options = ["-cstatement_timeout=30000", "-clock_timeout=10000", "-cidle_in_transaction_session_timeout=60000"]
        if role is not None:
            if not _SCHEMA_NAME.match(role):
                raise ValueError("invalid role name")
            options.append(f"-crole={role}")
        if schema is not None:
            if not _SCHEMA_NAME.match(schema):
                raise ValueError("invalid schema name")
            options.append(f"-csearch_path={schema},public")
        self._pool = ConnectionPool(conninfo, min_size=1, max_size=max_size, configure=_configure, open=True,
                                    kwargs={"options": " ".join(options), "connect_timeout": 10})
        try:
            self._pool.wait(timeout=15)
        except Exception:  # noqa: BLE001 - the cause may quote the URL
            self._pool.close()
            raise RuntimeError("could not connect to the audit database") from None

    def close(self) -> None:
        self._pool.close()

    def append(self, event: AuditEvent) -> str:
        # Re-validate: the nested `detail` dict can be edited after construction, which would skip the guard.
        checked = AuditEvent.model_validate(event.model_dump())
        payload = event_payload(checked)
        try:
            with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
                cur.execute(_LOCK)  # one writer at a time: the chain is a single line
                row = cur.execute("SELECT event_hash FROM audit_event ORDER BY seq DESC LIMIT 1").fetchone()
                prev = row[0] if row else None
                h = chain_hash(prev, payload)
                cur.execute(
                    "INSERT INTO audit_event (ts, actor, actor_role, case_id, action, object_ref, before_hash, "
                    "after_hash, detail, prev_hash, event_hash) "
                    "VALUES (%s::timestamptz, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (payload["ts"], checked.actor, checked.actor_role, checked.case_id, checked.action,
                     checked.object_ref, checked.before_hash, checked.after_hash, Jsonb(checked.detail), prev, h))
                return h
        except pgerr.DataError:
            raise errors.SchemaFailure("a value was rejected by the database") from None
        except (pgerr.LockNotAvailable, pgerr.QueryCanceled):
            raise errors.Conflict("the audit log was busy; retry the call") from None
        except pgerr.RaiseException as e:
            raise errors.PolicyViolation(str(e).splitlines()[0][:300]) from None
        except psycopg.OperationalError:
            raise RuntimeError("the audit database is unavailable") from None

    def head(self) -> str | None:
        """The newest event hash. Copy it somewhere the database owner cannot write (see `audit_chain`)."""
        with self._pool.connection() as conn:
            row = conn.execute("SELECT event_hash FROM audit_event ORDER BY seq DESC LIMIT 1").fetchone()
        return row[0] if row else None

    def recent(self, case_id: str | None = None, limit: int = 500) -> list[AuditEvent]:
        """The newest `limit` events (optionally of one case), oldest first: what the API's /audit serves."""
        limit = max(1, min(int(limit), 500))
        where, args = ("WHERE case_id = %s", (case_id,)) if case_id is not None else ("", ())
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT ts, actor, actor_role, case_id, action, object_ref, before_hash, after_hash, detail "
                f"FROM audit_event {where} ORDER BY seq DESC LIMIT {limit}", args).fetchall()
        return [AuditEvent(ts=r[0], actor=r[1], actor_role=r[2], case_id=r[3], action=r[4], object_ref=r[5],
                           before_hash=r[6], after_hash=r[7], detail=r[8] or {}) for r in reversed(rows)]

    def verify(self, expected_head: str | None = None) -> VerifyReport:
        with self._pool.connection() as conn, conn.cursor(name="audit_verify") as cur:
            cur.execute("SELECT seq, to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"'), actor, "
                        "actor_role, case_id, action, object_ref, before_hash, after_hash, detail, prev_hash, "
                        "event_hash FROM audit_event ORDER BY seq")

            def rows():
                for (seq, ts, actor, role, case_id, action, ref, bh, ah, detail, prev, eh) in cur:
                    payload = {"ts": ts, "actor": actor, "actor_role": role, "case_id": case_id, "action": action,
                               "object_ref": ref, "before_hash": bh, "after_hash": ah, "detail": detail}
                    yield ChainRow(seq, payload, prev, eh)
            return verify_rows(rows(), expected_head)
