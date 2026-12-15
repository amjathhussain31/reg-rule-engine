"""PostgreSQL `Registry` (ICD-1, P1.3). Same contract as `InMemoryRegistry`; both run the same `Icd1Suite`.

How it differs from the fake, and why:
- Every public call is ONE transaction under READ COMMITTED (the deployment trigger refuses any other level, and
  takes an advisory lock per rule hash and case). A deadlock is retried a few times.
- jsonb numbers are read back as `Decimal`, never `float` (`parse_float=Decimal`). Money is stored as decimal strings
  anyway; this only protects against a stray number.
- A rule's JSON is re-hashed on every read and compared with the stored `rule_hash`: content that was changed behind
  the registry's back is refused (invariants 5 and 6), not served.
- Labels: `artifact_label` holds each artefact's OWN label, `artifact_parent` the derived-from edges; `label_of` is a
  recursive query over them (`UNION`, so a cycle ends). Reads of a circular or an obligation show the current own label.
- A database constraint failure is translated into the contract's error taxonomy; nothing leaks a driver exception.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from decimal import Decimal

import psycopg
from psycopg import errors as pgerr
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb, set_json_loads
from psycopg_pool import ConnectionPool

from services.contracts import errors
from services.contracts.models import (
    ApprovalPack,
    CaseInfo,
    Decision,
    ImpactReport,
    Lineage,
    Mapping,
    Receipt,
    RuleRef,
    SnapshotPin,
)
from services.contracts.registry_support import (
    assert_int32,
    assert_plain_json,
    assert_result_hash,
    assert_storable,
    checked,
    identity,
    key_of,
    uuid5,
)
from services.registry.labels import Label
from services.registry.models import Circular, Clause, GroundingError, Obligation, check_grounding
from services.rules.backtest import verify_result_hash
from services.rules.dsl.canonical import rule_hash
from services.rules.dsl.schema import validate_rule

_SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_RETRIES = 3
_MAX_IDS = 500


def _loads(text: str | bytes):
    return json.loads(text, parse_float=Decimal)


def _configure(conn: psycopg.Connection) -> None:
    set_json_loads(_loads, conn)


def _json(model) -> Jsonb:
    return Jsonb(model.model_dump(mode="json"))


def _plain_conninfo(url: str) -> str:
    """Accept the project's `postgresql+psycopg://` form. A bad URL is refused WITHOUT echoing it: it carries the
    password, and the pool would otherwise log it on every retry."""
    plain = re.sub(r"^postgresql\+psycopg(?=:)", "postgresql", url)
    try:
        conninfo_to_dict(plain)
    except Exception:  # noqa: BLE001 - the driver's message quotes the URL
        raise ValueError("the database URL is not valid (not shown: it may hold a password)") from None
    return plain


class PostgresRegistry:
    def __init__(self, conninfo: str, *, schema: str | None = None, max_size: int = 4,
                 statement_timeout_ms: int = 30_000, lock_timeout_ms: int = 10_000,
                 role: str | None = None) -> None:
        conninfo = _plain_conninfo(conninfo)
        options = [f"-cstatement_timeout={int(statement_timeout_ms)}", f"-clock_timeout={int(lock_timeout_ms)}",
                   "-cidle_in_transaction_session_timeout=60000"]
        if role is not None:  # SET ROLE for the whole session: used to prove the services work with least privilege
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
        except Exception:  # noqa: BLE001 - never leave retrying workers behind, and never quote the cause
            self._pool.close()
            raise RuntimeError("could not connect to the registry database") from None

    def close(self) -> None:
        self._pool.close()

    # ---- transactions ----------------------------------------------------------------------------------------
    def _run[T](self, work: Callable[[psycopg.Cursor], T]) -> T:
        """Run `work` in one transaction; retry on a deadlock; translate driver errors."""
        for attempt in range(_RETRIES):
            try:
                with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
                    return work(cur)
            except pgerr.DeadlockDetected:
                if attempt == _RETRIES - 1:
                    raise errors.Conflict("the database reported a deadlock three times; retry the call") from None
                time.sleep(0.05 * (attempt + 1))
            except errors.ContractError:
                raise
            except pgerr.UniqueViolation as e:
                raise errors.Conflict(f"already stored with different content ({e.diag.constraint_name})") from e
            except pgerr.ForeignKeyViolation as e:
                raise errors.NotFound(f"a referenced row does not exist ({e.diag.constraint_name})") from e
            except pgerr.CheckViolation as e:
                raise errors.SchemaFailure(f"a database check failed ({e.diag.constraint_name})") from e
            except pgerr.RaiseException as e:  # raised by the immutability, label and deployment triggers
                message = str(e).splitlines()[0][:300]
                if "deployment" in message or "approval" in message:
                    raise errors.ApprovalInvalid(message) from e
                raise errors.PolicyViolation(message) from e
            except (pgerr.LockNotAvailable, pgerr.QueryCanceled):
                raise errors.Conflict("the database was busy (lock or statement timeout); retry the call") from None
            except pgerr.DataError:  # e.g. a NUL byte or a value too long: the message would echo the input
                raise errors.SchemaFailure("a value was rejected by the database") from None
            except psycopg.OperationalError:
                raise RuntimeError("the registry database is unavailable") from None
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _cap(ids_: Sequence[str]) -> None:
        if len(ids_) > _MAX_IDS:
            raise errors.SchemaFailure(f"at most {_MAX_IDS} ids per call")

    # ---- labels -------------------------------------------------------------------------------------------------
    @staticmethod
    def _register(cur, artifact_id: str, own: Label, parents: Sequence[str] = ()) -> None:
        cur.execute(
            "INSERT INTO artifact_label (artifact_id, label) VALUES (%s, %s) ON CONFLICT (artifact_id) DO UPDATE "
            "SET label = EXCLUDED.label, updated_at = now() "
            "WHERE label_rank(artifact_label.label) < label_rank(EXCLUDED.label)", (artifact_id, own.name))
        for parent in parents:
            cur.execute("INSERT INTO artifact_parent (child_id, parent_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (artifact_id, parent))

    @staticmethod
    def _link(cur, child: str, parent: str) -> None:
        cur.execute("INSERT INTO artifact_parent (child_id, parent_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (child, parent))

    @staticmethod
    def _own_label(cur, artifact_id: str) -> Label:
        row = cur.execute("SELECT label FROM artifact_label WHERE artifact_id = %s", (artifact_id,)).fetchone()
        return Label.parse(row[0]) if row else Label.PUBLIC

    @staticmethod
    def _label_of(cur, artifact_id: str) -> Label:
        if cur.execute("SELECT 1 FROM artifact_label WHERE artifact_id = %s", (artifact_id,)).fetchone() is None:
            raise errors.NotFound(f"no label for {artifact_id}")
        row = cur.execute(
            "WITH RECURSIVE anc (id) AS (SELECT %s::text UNION SELECT p.parent_id FROM artifact_parent p "
            "JOIN anc ON p.child_id = anc.id) "
            "SELECT l.label FROM anc JOIN artifact_label l ON l.artifact_id = anc.id "
            "ORDER BY label_rank(l.label) DESC LIMIT 1", (artifact_id,)).fetchone()
        return Label.parse(row[0])

    def label_of(self, artifact_id: str) -> Label:
        return self._run(lambda cur: self._label_of(cur, artifact_id))

    def set_label(self, artifact_id: str, label: Label) -> None:
        def work(cur):
            current = self._label_of(cur, artifact_id)
            if label < current:
                raise errors.PolicyViolation(f"labels never go down: {artifact_id} is {current.name}")
            cur.execute("UPDATE artifact_label SET label = %s, updated_at = now() "
                        "WHERE artifact_id = %s AND label_rank(label) < label_rank(%s)",
                        (label.name, artifact_id, label.name))
        self._run(work)

    # ---- cases ---------------------------------------------------------------------------------------------------
    def put_case(self, case: CaseInfo) -> str:
        case = checked(CaseInfo, case)
        if not identity(case.requested_by) or not identity(case.author):
            raise errors.SchemaFailure("a case needs a non-blank requester and author")

        def work(cur):
            cur.execute("INSERT INTO case_record (case_id, requested_by, author) VALUES (%s, %s, %s) "
                        "ON CONFLICT (case_id) DO NOTHING", (case.id, case.requested_by, case.author))
            stored = self._read_case(cur, case.id)
            if stored != case:
                raise errors.Conflict(f"case {case.id} already stored with a different requester or author")
            return case.id
        return self._run(work)

    @staticmethod
    def _read_case(cur, case_id: str) -> CaseInfo:
        row = cur.execute("SELECT case_id, requested_by, author FROM case_record WHERE case_id = %s",
                          (case_id,)).fetchone()
        if row is None:
            raise errors.NotFound(f"case {case_id}")
        return CaseInfo(id=row[0], requested_by=row[1], author=row[2])

    def get_case(self, case_id: str) -> CaseInfo:
        return self._run(lambda cur: self._read_case(cur, case_id))

    @staticmethod
    def _need_case(cur, case_id: str) -> None:
        if cur.execute("SELECT 1 FROM case_record WHERE case_id = %s", (case_id,)).fetchone() is None:
            raise errors.NotFound(f"case {case_id} does not exist; create it with put_case first")

    # ---- circulars and clauses --------------------------------------------------------------------------------
    def _read_circular(self, cur, circular_id: str) -> Circular | None:
        row = cur.execute(
            "SELECT circular_id, source_url, content_hash, title, issued, effective_from, supersedes "
            "FROM circular WHERE circular_id = %s", (circular_id,)).fetchone()
        if row is None:
            return None
        clauses = [Clause(id=c[0], circular_id=circular_id, path=c[1], text=c[2], page=c[3], refers_to=c[4])
                   for c in cur.execute("SELECT clause_id, path, text, page, refers_to FROM clause "
                                        "WHERE circular_id = %s ORDER BY clause_id COLLATE \"C\"",
                                        (circular_id,)).fetchall()]   # codepoint order = Python's sorted(): an
        # idempotent re-put compares equal under ANY database collation (en_US puts "preamble" before "Z")
        return Circular(id=row[0], source_url=row[1], content_hash=row[2], title=row[3], issued=row[4],
                        effective_from=row[5], supersedes=row[6], clauses=clauses,
                        label=self._label_of(cur, f"circular:{circular_id}"))

    def put_circular(self, circular: Circular) -> None:
        circular = checked(Circular, circular)
        circular = circular.model_copy(update={"clauses": sorted(circular.clauses, key=lambda c: c.id)})
        seen: set[str] = set()
        for c in circular.clauses:
            if c.id in seen or c.id.startswith("clause:"):
                raise errors.SchemaFailure(f"clause id {c.id!r} is repeated or starts with 'clause:'")
            seen.add(c.id)
            assert_int32(c.page, "clause page")
            if c.circular_id != circular.id:
                raise errors.SchemaFailure(f"clause {c.id} says it belongs to {c.circular_id}, not {circular.id}")

        def work(cur):
            cur.execute(
                "INSERT INTO circular (circular_id, source_url, content_hash, title, issued, effective_from, "
                "supersedes) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (circular_id) DO NOTHING",
                (circular.id, circular.source_url, circular.content_hash, circular.title, circular.issued,
                 circular.effective_from, circular.supersedes))
            created = cur.rowcount == 1
            if not created:
                stored = self._read_circular(cur, circular.id)
                if stored.model_copy(update={"label": circular.label}) != circular:
                    raise errors.Conflict(f"circular {circular.id} already stored with different content")
                return
            taken = cur.execute("SELECT clause_id FROM clause WHERE clause_id = ANY(%s)",
                                ([c.id for c in circular.clauses],)).fetchone()
            if taken is not None:  # a clause id is owned by the first circular that stored it
                raise errors.Conflict(f"clause {taken[0]} is already stored; obligations may be grounded on it")
            for c in circular.clauses:
                cur.execute("INSERT INTO clause (clause_id, circular_id, path, text, page, refers_to) "
                            "VALUES (%s, %s, %s, %s, %s, %s)", (c.id, circular.id, c.path, c.text, c.page, c.refers_to))
            self._register(cur, f"circular:{circular.id}", circular.label)
            for c in circular.clauses:
                self._register(cur, f"clause:{c.id}", Label.PUBLIC, [f"circular:{circular.id}"])
        self._run(work)

    def get_circular(self, circular_id: str) -> Circular:
        def work(cur):
            found = self._read_circular(cur, key_of("circular", circular_id))
            if found is None:
                raise errors.NotFound(f"circular {circular_id}")
            return found
        return self._run(work)

    @staticmethod
    def _read_clause(cur, clause_id: str) -> Clause:
        row = cur.execute("SELECT clause_id, circular_id, path, text, page, refers_to FROM clause "
                          "WHERE clause_id = %s", (clause_id,)).fetchone()
        if row is None:
            raise errors.NotFound(f"clause {clause_id}")
        return Clause(id=row[0], circular_id=row[1], path=row[2], text=row[3], page=row[4], refers_to=row[5])

    def get_clause(self, clause_id: str) -> Clause:
        return self._run(lambda cur: self._read_clause(cur, key_of("clause", clause_id)))

    # ---- obligations ---------------------------------------------------------------------------------------------
    def _read_obligation(self, cur, key: str) -> Obligation | None:
        row = cur.execute(
            "SELECT obligation_id, clause_id, modality, actor, action, condition, threshold, deadline_days, "
            "effective_from, span_text, span_hash, automatable, extraction FROM obligation WHERE obligation_id = %s",
            (key,)).fetchone()
        if row is None:
            return None
        return Obligation(id=row[0], clause_id=row[1], modality=row[2], actor=row[3], action=row[4], condition=row[5],
                          threshold=row[6], deadline_days=row[7], effective_from=row[8], span_text=row[9],
                          span_hash=row[10], automatable=row[11], extraction=row[12],
                          label=self._label_of(cur, f"obligation:{key}"))

    def put_obligations(self, case_id: str, items: Sequence[Obligation]) -> list[str]:
        def work(cur):
            staged: dict[str, Obligation] = {}
            for raw in items:  # validate everything first: all-or-nothing
                ob = checked(Obligation, raw)
                assert_int32(ob.deadline_days, "obligation deadline_days")
                assert_plain_json(ob.condition, "obligation condition")
                assert_plain_json(ob.extraction, "obligation extraction")
                clause = self._read_clause(cur, key_of("clause", ob.clause_id))
                try:
                    check_grounding(ob, clause)
                except GroundingError as e:
                    raise errors.GroundingFailure(str(e)) from e
                for known in (self._read_obligation(cur, ob.id), staged.get(ob.id)):
                    if known is not None and known.model_copy(update={"label": ob.label}) != ob:
                        raise errors.Conflict(f"obligation {ob.id} already stored with different content")
                staged[ob.id] = ob
            out = []
            for key, ob in staged.items():
                inserted = cur.execute(
                    "INSERT INTO obligation (obligation_id, clause_id, modality, actor, action, condition, threshold, "
                    "deadline_days, effective_from, span_text, span_hash, automatable, extraction) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING "
                    "RETURNING obligation_id",
                    (key, ob.clause_id, ob.modality, ob.actor, ob.action, Jsonb(ob.condition),
                     _json(ob.threshold) if ob.threshold is not None else None, ob.deadline_days, ob.effective_from,
                     ob.span_text, ob.span_hash, ob.automatable, Jsonb(ob.extraction))).fetchone()
                if inserted is None:  # someone stored it since we looked: it must be the same content
                    stored = self._read_obligation(cur, key)
                    if stored.model_copy(update={"label": ob.label}) != ob:
                        raise errors.Conflict(f"obligation {ob.id} already stored with different content")
                self._register(cur, f"obligation:{key}", ob.label, [f"clause:{ob.clause_id}"])
                out.append(f"obligation:{key}")
            return out
        return self._run(work)

    def get_obligations(self, ids_: Sequence[str]) -> list[Obligation]:
        def work(cur):
            self._cap(ids_)
            out = []
            for i in ids_:
                found = self._read_obligation(cur, key_of("obligation", i))
                if found is None:
                    raise errors.NotFound(f"obligation {i}")
                try:  # stored text is checked again: an edited span must not be served as grounded
                    check_grounding(found, self._read_clause(cur, found.clause_id))
                except GroundingError as e:
                    raise errors.Conflict(f"stored obligation {found.id} is no longer grounded: it was changed") from e
                out.append(found)
            return out
        return self._run(work)

    # ---- mappings --------------------------------------------------------------------------------------------------
    @staticmethod
    def _read_mapping(cur, mapping_id: str) -> Mapping | None:
        row = cur.execute(
            "SELECT mapping_id, obligation_id, verdict, policy_clause_ids, policy_hashes::text[], rule_ids, "
            "explanation, required_fields, backtestable FROM mapping WHERE mapping_id = %s", (mapping_id,)).fetchone()
        if row is None:
            return None
        return Mapping(id=row[0], obligation_id=f"obligation:{row[1]}", verdict=row[2], policy_clause_ids=row[3],
                       policy_hashes=row[4], rule_ids=row[5], explanation=row[6], required_fields=row[7],
                       backtestable=row[8])

    def put_mapping(self, case_id: str, mapping: Mapping, label: Label = Label.INTERNAL) -> str:
        mapping = checked(Mapping, mapping)

        def work(cur):
            self._need_case(cur, case_id)
            okey = key_of("obligation", mapping.obligation_id)
            if cur.execute("SELECT 1 FROM obligation WHERE obligation_id = %s", (okey,)).fetchone() is None:
                raise errors.NotFound(f"obligation {mapping.obligation_id}")
            existing = self._read_mapping(cur, mapping.id)
            if existing is not None and cur.execute("SELECT case_id FROM mapping WHERE mapping_id = %s",
                                                    (mapping.id,)).fetchone()[0] != case_id:
                raise errors.Conflict(f"mapping {mapping.id} belongs to another case")
            if existing is not None and existing != mapping:
                raise errors.Conflict(f"mapping {mapping.id} already stored with different content")
            if existing is None:
                cur.execute(
                    "INSERT INTO mapping (mapping_id, case_id, obligation_id, verdict, policy_clause_ids, "
                    "policy_hashes, rule_ids, explanation, required_fields, backtestable) "
                    "VALUES (%s, %s, %s, %s, %s, %s::sha256_hash[], %s, %s, %s, %s)",
                    (mapping.id, case_id, okey, mapping.verdict, mapping.policy_clause_ids, mapping.policy_hashes,
                     mapping.rule_ids, mapping.explanation, mapping.required_fields, mapping.backtestable))
            floor = Label.INTERNAL if mapping.policy_clause_ids else Label.PUBLIC  # policies are internal documents
            self._register(cur, mapping.id, max(label, floor), [f"obligation:{okey}"])
            for rule_artifact in mapping.rule_ids:  # a rule derived from this mapping inherits its label
                self._link(cur, rule_artifact, mapping.id)
            return mapping.id
        return self._run(work)

    def get_mappings(self, ids_: Sequence[str]) -> list[Mapping]:
        def work(cur):
            self._cap(ids_)
            out = []
            for i in ids_:
                found = self._read_mapping(cur, i)
                if found is None:
                    raise errors.NotFound(f"mapping {i}")
                out.append(found)
            return out
        return self._run(work)

    # ---- rules -----------------------------------------------------------------------------------------------------
    @staticmethod
    def _rule_row(cur, ref: RuleRef) -> tuple[dict, str, str, str]:
        """(content, case_id, author, rule_hash) of a stored version, after checking the reference and re-hashing."""
        row = cur.execute("SELECT body, case_id, author, rule_hash FROM rule_version "
                          "WHERE rule_id = %s AND version = %s", (ref.rule_id, ref.version)).fetchone()
        if row is None:
            raise errors.NotFound(f"rule {ref.rule_id}@{ref.version}")
        body, case_id, author, stored_hash = row
        if stored_hash != ref.rule_hash:
            raise errors.Conflict(f"rule {ref.rule_id}@{ref.version} has a different hash than the reference")
        try:
            actual = rule_hash(validate_rule(body))
        except (ValueError, TypeError) as e:
            raise errors.Conflict(f"stored rule {ref.rule_id}@{ref.version} no longer validates") from e
        if actual != stored_hash:
            raise errors.Conflict(f"stored rule {ref.rule_id}@{ref.version} does not match its hash: it was changed")
        return body, case_id, author, stored_hash

    def put_rule_version(self, rule: dict, case_id: str, author: str) -> RuleRef:
        assert_storable(rule, "rule")
        assert_storable(author, "author")
        if not identity(author):
            raise errors.SchemaFailure("a rule version needs a non-blank author")
        try:
            compiled = validate_rule(rule)
        except (ValueError, TypeError) as e:
            raise errors.SchemaFailure(f"rule failed validation: {type(e).__name__}") from e
        h = rule_hash(compiled)
        rid, version = compiled.rule.id, compiled.rule.version
        ref = RuleRef(rule_id=rid, version=version, rule_hash=h)

        def work(cur):
            self._need_case(cur, case_id)
            cur.execute("INSERT INTO rule (rule_id, case_id) VALUES (%s, %s) ON CONFLICT (rule_id) DO NOTHING",
                        (rid, case_id))
            owner = cur.execute("SELECT case_id FROM rule WHERE rule_id = %s", (rid,)).fetchone()[0]
            if owner != case_id:
                raise errors.Conflict(f"rule {rid} already belongs to case {owner}")
            existing = cur.execute("SELECT rule_hash FROM rule_version WHERE rule_id = %s AND version = %s",
                                   (rid, version)).fetchone()
            if existing is not None:
                if existing[0] != h:
                    raise errors.Conflict(f"rule {rid}@{version} is immutable; content differs")
                return ref  # idempotent; the stored row is untouched
            twin = cur.execute("SELECT rule_id, version FROM rule_version WHERE rule_hash = %s", (h,)).fetchone()
            if twin is not None:  # the hash ignores version and status: a new version must change the content
                raise errors.Conflict(f"identical content is already stored as {twin[0]}@{twin[1]}")
            cur.execute("INSERT INTO rule_version (rule_id, version, rule_hash, body, case_id, author, effective_date) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (rid, version, h, Jsonb(rule), case_id, author, compiled.rule.effective.from_))
            okey = key_of("obligation", compiled.rule.provenance.obligation)
            self._register(cur, f"rule:{rid}@{version}", Label.INTERNAL, [f"obligation:{okey}"])
            return ref
        return self._run(work)

    def get_rule_version(self, ref: RuleRef) -> dict:
        ref = checked(RuleRef, ref)
        return self._run(lambda cur: self._rule_row(cur, ref)[0])

    def list_rules(self, *, rule_id: str | None = None, status: str | None = None,
                   queue: str | None = None) -> list[RuleRef]:
        def work(cur):
            rows = cur.execute(
                "SELECT rule_id, version, rule_hash FROM rule_version "
                "WHERE (%(r)s::text IS NULL OR rule_id = %(r)s) AND (%(s)s::text IS NULL OR body->>'status' = %(s)s) "
                "AND (%(q)s::text IS NULL OR body->'action'->>'queue' = %(q)s) ORDER BY rule_id, version",
                {"r": rule_id, "s": status, "q": queue}).fetchall()
            return [RuleRef(rule_id=r[0], version=r[1], rule_hash=r[2]) for r in rows]
        return self._run(work)

    # ---- impact reports -----------------------------------------------------------------------------------------
    def put_snapshot_pin(self, pin: SnapshotPin) -> str:
        pin = checked(SnapshotPin, pin)
        if not pin.synthetic and pin.label < Label.RESTRICTED:
            raise errors.PolicyViolation("a snapshot of real data must be pinned as RESTRICTED")

        def work(cur):
            cur.execute("INSERT INTO snapshot_pin (snapshot_id, snapshot_hash, label, synthetic, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (snapshot_id) DO NOTHING",
                        (pin.snapshot_id, pin.snapshot_hash, pin.label.name, pin.synthetic, pin.expires_at))
            if self._read_pin(cur, pin.snapshot_id) != pin:
                raise errors.Conflict(
                    f"{pin.snapshot_id} is already pinned with a different hash, label or synthetic flag")
            return pin.snapshot_id
        return self._run(work)

    @staticmethod
    def _read_pin(cur, snapshot_id: str) -> SnapshotPin:
        assert_storable(snapshot_id, "snapshot id")
        row = cur.execute("SELECT snapshot_hash, label, synthetic, expires_at FROM snapshot_pin "
                          "WHERE snapshot_id = %s", (snapshot_id,)).fetchone()
        if row is None:
            raise errors.NotFound(f"no pin for {snapshot_id}")
        return SnapshotPin(snapshot_id=snapshot_id, snapshot_hash=row[0], label=Label.parse(row[1]), synthetic=row[2],
                           expires_at=row[3])

    def get_snapshot_pin(self, snapshot_id: str) -> SnapshotPin:
        return self._run(lambda cur: self._read_pin(cur, snapshot_id))

    def put_impact_report(self, report: ImpactReport, case_id: str) -> str:
        report = checked(ImpactReport, report)
        assert_result_hash(report)

        def work(cur):
            self._need_case(cur, case_id)
            versions = cur.execute("SELECT rule_id, version FROM rule_version WHERE rule_hash = %s ORDER BY 1, 2",
                                   (report.rule_hash,)).fetchall()
            if not versions:
                raise errors.NotFound("no stored rule has the report's rule_hash")
            for rid, ver in versions:  # a result is never built on rule content that no longer matches its hash
                self._rule_row(cur, RuleRef(rule_id=rid, version=ver, rule_hash=report.rule_hash))
            row = cur.execute("SELECT report FROM impact_report WHERE impact_id = %s", (report.id,)).fetchone()
            if row is None:  # invariant 5: one result per (rule, snapshot, engine, label)
                clash = cur.execute(
                    "SELECT 1 FROM impact_report WHERE rule_hash = %s AND snapshot_id = %s AND snapshot_hash = %s "
                    "AND engine_version = %s AND report->>'label' = %s LIMIT 1",
                    (report.rule_hash, report.snapshot_id, report.snapshot_hash, report.engine_version,
                     report.label.name)).fetchone()
                if clash is not None:
                    raise errors.Conflict("a different result is already stored for this rule, snapshot and engine")
            if row is not None:
                if ImpactReport.model_validate(row[0]) != report:
                    raise errors.Conflict(f"impact {report.id} is pinned to a different result")
            else:
                cur.execute(
                    "INSERT INTO impact_report (impact_id, case_id, rule_hash, snapshot_id, snapshot_hash, "
                    "engine_version, records, fires, fire_rate, report, result_hash) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (report.id, case_id, report.rule_hash, report.snapshot_id, report.snapshot_hash,
                     report.engine_version, report.records, report.fires, report.fire_rate, _json(report),
                     report.result_hash))
            self._register(cur, report.id, Label.parse(report.label) if isinstance(report.label, str) else report.label,
                           [f"rule:{r}@{v}" for r, v in versions])
            for (pack_id,) in cur.execute("SELECT pack_id FROM approval_pack WHERE rule_hash = %s",
                                          (report.rule_hash,)).fetchall():
                self._link(cur, pack_id, report.id)  # a pack for this rule also derives from its later impacts
            return report.id
        return self._run(work)

    def get_impact_report(self, impact_id: str) -> ImpactReport:
        def work(cur):
            row = cur.execute("SELECT report, rule_hash, snapshot_hash, records, fires, result_hash FROM impact_report "
                              "WHERE impact_id = %s", (impact_id,)).fetchone()
            if row is None:
                raise errors.NotFound(f"impact {impact_id}")
            report = ImpactReport.model_validate(row[0])
            columns = (report.rule_hash, report.snapshot_hash, report.records, report.fires, report.result_hash)
            if columns != tuple(row[1:]) or not verify_result_hash(report):  # invariant 5: a changed result is refused
                raise errors.Conflict(f"stored impact report {impact_id} does not match its hash: it was changed")
            return report
        return self._run(work)

    # ---- approval packs ------------------------------------------------------------------------------------------
    def put_approval_pack(self, pack: ApprovalPack) -> str:
        pack = checked(ApprovalPack, pack)

        def work(cur):
            _body, rule_case, _author, _h = self._rule_row(cur, pack.rule)
            if pack.lineage.rule != pack.rule:
                raise errors.Conflict("the pack's lineage is for a different rule than the pack")
            if pack.case_id != rule_case:
                raise errors.Conflict("the pack's case is not the rule's case")
            for impact_id in pack.lineage.impacts:
                row = cur.execute("SELECT rule_hash FROM impact_report WHERE impact_id = %s", (impact_id,)).fetchone()
                if row is None:
                    raise errors.NotFound(f"the pack lists {impact_id}, which is not stored")
                if row[0] != pack.rule.rule_hash:
                    raise errors.Conflict(f"{impact_id} is an impact report for a different rule")
            row = cur.execute("SELECT body FROM approval_pack WHERE pack_id = %s", (pack.id,)).fetchone()
            if row is not None:
                if ApprovalPack.model_validate(row[0]) != pack:
                    raise errors.Conflict(f"pack {pack.id} is what the approver reviews; it cannot be replaced")
            else:
                cur.execute("INSERT INTO approval_pack (pack_id, case_id, rule_id, version, rule_hash, body) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            (pack.id, pack.case_id, pack.rule.rule_id, pack.rule.version, pack.rule.rule_hash,
                             _json(pack)))
            parents = [f"rule:{pack.rule.rule_id}@{pack.rule.version}", *pack.lineage.impacts]
            parents += [r[0] for r in cur.execute("SELECT impact_id FROM impact_report WHERE rule_hash = %s",
                                                  (pack.rule.rule_hash,)).fetchall()]
            self._register(cur, pack.id, Label.parse(pack.label) if isinstance(pack.label, str) else pack.label,
                           parents)
            return pack.id
        return self._run(work)

    def get_approval_pack(self, pack_id: str) -> ApprovalPack:
        def work(cur):
            row = cur.execute("SELECT body FROM approval_pack WHERE pack_id = %s", (pack_id,)).fetchone()
            if row is None:
                raise errors.NotFound(f"pack {pack_id}")
            return ApprovalPack.model_validate(row[0])
        return self._run(work)

    # ---- approvals and deployments ---------------------------------------------------------------------------
    def record_approval(self, case_id: str, ref: RuleRef, decision: Decision) -> str:
        ref, decision = checked(RuleRef, ref), checked(Decision, decision)

        def work(cur):
            _body, rule_case, author, _h = self._rule_row(cur, ref)
            if rule_case != case_id:
                raise errors.Conflict("the rule belongs to a different case")
            if decision.rule_hash != ref.rule_hash:
                raise errors.Conflict("the decision was made on a different rule hash")
            if decision.decision == "approve" and identity(decision.approver) == identity(author):
                # Author only: the requester check lives in the workflow and OPA (P7.1), on stable subject ids.
                raise errors.PolicyViolation("the author of a rule cannot approve it")
            aid = "approval:" + uuid5(case_id, f"{ref.rule_id}@{ref.version}", ref.rule_hash, decision.approver,
                                      decision.decision)
            inserted = cur.execute(
                "INSERT INTO approval (approval_id, case_id, rule_id, version, rule_hash, approver, decision, comment) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (approval_id) DO NOTHING RETURNING approval_id",
                (aid, case_id, ref.rule_id, ref.version, ref.rule_hash, decision.approver, decision.decision,
                 decision.comment)).fetchone()
            if inserted is None:
                # Re-recording moves the decision to the front: the first insert got its event from a trigger, a repeat
                # needs one of its own. The id is content-addressed; only the comment is free, so it is checked.
                stored = cur.execute("SELECT comment FROM approval WHERE approval_id = %s", (aid,)).fetchone()[0]
                if stored != decision.comment:
                    raise errors.Conflict("this decision was already recorded with a different comment")
                cur.execute("INSERT INTO approval_event (approval_id) VALUES (%s)", (aid,))
            self._register(cur, aid, Label.INTERNAL, [f"rule:{ref.rule_id}@{ref.version}"])
            return aid
        return self._run(work)

    def record_deployment(self, case_id: str, receipt: Receipt, approval_id: str) -> str:
        receipt = checked(Receipt, receipt)

        def work(cur):
            row = cur.execute("SELECT case_id, rule_id, version, rule_hash, decision FROM approval "
                              "WHERE approval_id = %s", (approval_id,)).fetchone()
            if row is None:
                raise errors.NotFound(f"approval {approval_id}")
            a_case, rule_id, version, a_hash, a_decision = row
            if a_case != case_id:
                raise errors.ApprovalInvalid("the approval belongs to a different case")
            if a_decision != "approve":
                raise errors.ApprovalInvalid("the approval is not an approve decision")
            if receipt.rule_hash != a_hash:
                raise errors.ApprovalInvalid("the receipt is for a different rule hash than the approval")
            if receipt.status not in ("PUBLISHED", "ACTIVE"):
                raise errors.ApprovalInvalid(f"a {receipt.status} receipt is not a deployment")
            self._rule_row(cur, RuleRef(rule_id=rule_id, version=version, rule_hash=a_hash))  # re-hash: S1
            overridden = cur.execute(
                "SELECT 1 FROM approval a2 JOIN approval_event e2 ON e2.approval_id = a2.approval_id "
                "WHERE a2.rule_hash = %s AND a2.case_id = %s AND a2.decision <> 'approve' "
                "AND e2.seq > (SELECT max(seq) FROM approval_event WHERE approval_id = %s) LIMIT 1",
                (a_hash, case_id, approval_id)).fetchone()
            if overridden is not None:  # the trigger checks this again under a lock: this gives the clear error first
                raise errors.ApprovalInvalid("a later decision on this rule overrides the approval")
            did = "deployment:" + uuid5(case_id, approval_id, receipt.engine, receipt.artifact_id)
            inserted = cur.execute(
                "INSERT INTO deployment (deployment_id, case_id, rule_id, version, rule_hash, approval_id, engine, "
                "artifact_id, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING "
                "RETURNING deployment_id",
                (did, case_id, rule_id, version, a_hash, approval_id, receipt.engine, receipt.artifact_id,
                 receipt.status)).fetchone()
            if inserted is None:  # already recorded: the same facts are idempotent, anything else is a conflict
                same = cur.execute(
                    "SELECT 1 FROM deployment WHERE deployment_id = %s AND approval_id = %s AND engine = %s "
                    "AND artifact_id = %s AND status = %s", (did, approval_id, receipt.engine, receipt.artifact_id,
                                                             receipt.status)).fetchone()
                if same is None:
                    raise errors.Conflict(f"{did} is already recorded with different facts (for example a status)")
            self._register(cur, did, Label.INTERNAL, [approval_id])
            return did
        return self._run(work)

    # ---- lineage ----------------------------------------------------------------------------------------------------
    def lineage(self, ref: RuleRef) -> Lineage:
        ref = checked(RuleRef, ref)

        def work(cur):
            body, _case, _author, _h = self._rule_row(cur, ref)
            rule_artifact = f"rule:{ref.rule_id}@{ref.version}"
            okey = key_of("obligation", (body.get("provenance") or {}).get("obligation", ""))
            row = cur.execute("SELECT clause_id FROM obligation WHERE obligation_id = %s", (okey,)).fetchone()
            obligations = [f"obligation:{okey}"] if row else []
            clauses = [f"clause:{row[0]}"] if row else []
            maps = cur.execute("SELECT mapping_id, policy_clause_ids FROM mapping WHERE %s = ANY(rule_ids) "
                               "ORDER BY mapping_id", (rule_artifact,)).fetchall()
            policy_ids = list(dict.fromkeys(p for _m, ps in maps for p in ps))
            impacts = [r[0] for r in cur.execute("SELECT impact_id FROM impact_report WHERE rule_hash = %s "
                                                 "ORDER BY impact_id", (ref.rule_hash,)).fetchall()]
            approvals = [r[0] for r in cur.execute(
                "SELECT approval_id FROM approval WHERE rule_id = %s AND version = %s AND rule_hash = %s "
                "ORDER BY approval_id", (ref.rule_id, ref.version, ref.rule_hash)).fetchall()]
            deployments = [r[0] for r in cur.execute(
                "SELECT deployment_id FROM deployment WHERE approval_id = ANY(%s) ORDER BY deployment_id",
                (approvals,)).fetchall()]
            return Lineage(rule=ref, clauses=clauses, obligations=obligations, policy_clause_ids=policy_ids,
                           mappings=[m for m, _ps in maps], impacts=impacts, approvals=approvals,
                           deployments=deployments)
        return self._run(work)


@contextmanager
def open_registry(conninfo: str, *, schema: str | None = None) -> Iterator[PostgresRegistry]:
    registry = PostgresRegistry(conninfo, schema=schema)
    try:
        yield registry
    finally:
        registry.close()
