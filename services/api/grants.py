"""Per-case approval REFERENCES held by the API (`token:<uuid>` strings and the approval ids), never signed tokens.

`MemoryGrants` for tests and the in-process demo; `PostgresGrants` (migration 0010) in the deployed app, so an API
restart between the approvals and the rollout start loses nothing."""
from __future__ import annotations

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from services.registry.postgres import _configure, _plain_conninfo

KINDS = ("publish", "canary", "live")


class MemoryGrants:
    def __init__(self, limit: int = 1000):
        self._g: dict[str, dict] = {}
        self._limit = limit

    def remember(self, case_id: str, **kw) -> None:
        if case_id not in self._g and len(self._g) >= self._limit:
            self._g.pop(next(iter(self._g)))
        self._g.setdefault(case_id, {}).update(kw)

    def get(self, case_id: str) -> dict:
        return dict(self._g.get(case_id, {}))


class PostgresGrants:
    def __init__(self, conninfo: str, *, schema: str | None = None):
        options = "-cstatement_timeout=15000" + (f" -csearch_path={schema},public" if schema else "")
        self._pool = ConnectionPool(_plain_conninfo(conninfo), min_size=1, max_size=2, configure=_configure, open=True,
                                    kwargs={"options": options, "connect_timeout": 10})
        try:
            self._pool.wait(timeout=15)
        except Exception:  # noqa: BLE001 - never quote the cause (the URL may carry a password)
            self._pool.close()
            raise RuntimeError("could not connect to the grants database") from None

    def close(self) -> None:
        self._pool.close()

    def remember(self, case_id: str, **kw) -> None:
        with self._pool.connection() as c, c.transaction():
            for kind, body in kw.items():
                if kind not in KINDS:
                    raise ValueError(f"unknown grant kind {kind!r}")
                c.execute("INSERT INTO case_grant (case_id, kind, body) VALUES (%s, %s, %s)",
                          (case_id, kind, Jsonb(body)))

    def get(self, case_id: str) -> dict:
        with self._pool.connection() as c:
            rows = c.execute("SELECT DISTINCT ON (kind) kind, body FROM case_grant WHERE case_id = %s "
                             "ORDER BY kind, id DESC", (case_id,)).fetchall()
        return {k: b for k, b in rows}
