"""PostgreSQL forms of the approval state (ADR 0005): token vault, used-nonce set, approvers, acknowledged flags and
the engine observations the monitor reads. Same interfaces as the in-memory classes in `tokens.py`.

Who touches what (a deployment rule, not enforced by the database yet: one login role for everything is an open P9.2
item): the APPROVAL service writes `approval_token`, `approver_record`, `guardrail_ack`; the DEPLOYMENT zone reads
`approval_token` and writes `token_nonce`; the ENGINE side writes `engine_observation` and the MONITOR reads it.
Every table is append-only (migration 0009). A consumed nonce can never be un-consumed.
"""
from __future__ import annotations

import json
import uuid

from psycopg_pool import ConnectionPool

from services.contracts import errors
from services.contracts.models import ApprovalClaims, ApprovalToken
from services.registry.postgres import _configure, _plain_conninfo


class _Pg:
    def __init__(self, conninfo: str, *, schema: str | None = None, max_size: int = 2):
        options = "-cstatement_timeout=15000 -clock_timeout=10000"
        if schema is not None:
            options += f" -csearch_path={schema},public"
        self._pool = ConnectionPool(_plain_conninfo(conninfo), min_size=1, max_size=max_size, configure=_configure,
                                    open=True, kwargs={"options": options, "connect_timeout": 10})
        try:
            self._pool.wait(timeout=15)
        except Exception:  # noqa: BLE001 - never quote the cause: it may carry the URL
            self._pool.close()
            raise RuntimeError("could not connect to the approval database") from None

    def close(self) -> None:
        self._pool.close()

    def _exec(self, sql: str, args: tuple = (), *, fetch: bool = False):
        with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall() if fetch else cur.rowcount


class PostgresTokenVault(_Pg):
    """Signed tokens by reference. The approval service calls `put`; only the deployment zone calls `redeem`."""

    def put(self, token: ApprovalToken) -> str:
        ref = f"token:{uuid.uuid4()}"
        self._exec("INSERT INTO approval_token (token_ref, token) VALUES (%s, %s)",
                   (ref, token.token.get_secret_value()))
        return ref

    def redeem(self, ref: str) -> ApprovalToken:
        from services.approval.tokens import _unb64
        rows = self._exec("SELECT token FROM approval_token WHERE token_ref = %s", (ref,), fetch=True) \
            if isinstance(ref, str) and len(ref) <= 64 else []
        if not rows:
            raise errors.NotFound("unknown approval reference")
        raw = rows[0][0]
        claims = ApprovalClaims.model_validate(json.loads(_unb64(raw.split(".")[0])))
        return ApprovalToken(token=raw, claims=claims)


class PostgresNonces(_Pg):
    """Single use, shared by every deploy worker: the INSERT is the atomic consume."""

    def consume(self, nonce: str, rule_hash: str) -> bool:
        return self._exec("INSERT INTO token_nonce (nonce, rule_hash) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                          (nonce, rule_hash)) == 1

    def seen(self, nonce: str) -> bool:
        return bool(self._exec("SELECT 1 FROM token_nonce WHERE nonce = %s", (nonce,), fetch=True))


class PostgresApprovalState(_Pg):
    def add_approver(self, rule_hash: str, who: str) -> None:
        self._exec("INSERT INTO approver_record (rule_hash, approver) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                   (rule_hash, who))

    def approvers(self, rule_hash: str) -> list[str]:
        return [r[0] for r in self._exec("SELECT approver FROM approver_record WHERE rule_hash = %s ORDER BY approver",
                                         (rule_hash,), fetch=True)]

    def acknowledge(self, rule_hash: str, flags: list[str]) -> None:
        for f in flags:
            self._exec("INSERT INTO guardrail_ack (rule_hash, flag) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                       (rule_hash, f))

    def acknowledged(self, rule_hash: str) -> list[str]:
        return [r[0] for r in self._exec("SELECT flag FROM guardrail_ack WHERE rule_hash = %s ORDER BY flag",
                                         (rule_hash,), fetch=True)]


class PostgresObservations(_Pg):
    """What the engine saw: written by the engine side (item 6's feed), read by the monitor."""

    def record(self, rule_hash: str, stage: str, alerts: int, records: int) -> None:
        self._exec("INSERT INTO engine_observation (rule_hash, stage, alerts, records) VALUES (%s, %s, %s, %s)",
                   (rule_hash, stage, alerts, records))

    def totals(self, rule_hash: str, stage: str) -> tuple[int, int]:
        r = self._exec("SELECT COALESCE(sum(alerts), 0), COALESCE(sum(records), 0) FROM engine_observation "
                       "WHERE rule_hash = %s AND stage = %s", (rule_hash, stage), fetch=True)[0]
        return int(r[0]), int(r[1])
