"""Backtest service (P2.4): replay a pinned snapshot through a rule and produce an `ImpactReport`.

Design notes:
- The run is deterministic code. DuckDB executes the SQL the compiler emits (decision D7); for snapshots up to
  `cross_check_max_records` rows the independent Python evaluator also runs and any disagreement is an
  `EvaluatorMismatch`, never a quiet pick of one answer.
- Invariant 5: the report is pinned to (rule hash, snapshot hash, engine version) and carries a `result_hash` over
  everything that makes up the result. Same inputs give the same hash, and so the same impact id (a UUIDv5 of it).
  Nothing time-dependent or random is part of the hash.
- Data minimisation: sample alerts carry only business values of already-masked rows (no customer or account id).
- A rule that needs a field the snapshot lacks is UNBACKTESTABLE (P2.5); it is refused before anything runs.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal

import duckdb
import pyarrow as pa

from services.contracts import errors
from services.contracts.models import AuditEvent, FireDelta, ImpactReport, MaskedAlert, RuleRef, SegmentStat
from services.registry.labels import Label

from .dsl.canonical import rule_hash
from .dsl.compile_sql import compile_to_sql
from .dsl.evaluate import evaluate_rule
from .dsl.fields import FIELDS
from .dsl.schema import CompiledRule, validate_rule
from .guardrails import (
    NOT_CROSS_CHECKED,
    GuardrailConfig,
    assert_backtestable,
    assert_no_masked_identifier_tests,
    evaluate_guardrails,
    required_fields,
)
from .snapshot import ParquetSnapshotStore

# Bump when the meaning of a result can change (semantics, report layout). The DuckDB version is included because
# the SQL engine and the Arrow reader are part of what produced the numbers.
ENGINE_VERSION = f"dsl1.0/duckdb-{duckdb.__version__}/pyarrow-{pa.__version__}"
MAX_SAMPLES = 10
_RATE_SCALE = Decimal("0.000001")
_IMPACT_NAMESPACE = uuid.UUID("6f1d2c64-0b1e-5a52-9d57-3f5e7a1b9c10")
_PLACEHOLDER_HASH = "sha256:" + "0" * 64
_PLACEHOLDER_ID = "impact:00000000-0000-4000-8000-000000000000"
# report key -> DSL field; only fields that carry no identity are ever shown in samples
_SAMPLE_FIELDS = {"type": "txn.type", "amount": "txn.amount", "currency": "txn.currency", "channel": "txn.channel",
                  "country": "txn.country", "segment": "customer.segment"}


def _sandboxed_connection():
    """In-memory DuckDB that cannot read files, reach the network or load extensions, so a future compiler bug
    cannot become a data leak. The configuration is locked before any rule SQL runs."""
    con = duckdb.connect(":memory:", config={
        "enable_external_access": False, "autoinstall_known_extensions": False, "autoload_known_extensions": False})
    con.execute("SET lock_configuration = true")
    return con


def _rate(fires: int, records: int) -> Decimal:
    if not records:
        return Decimal(0)
    return (Decimal(fires) / Decimal(records)).quantize(_RATE_SCALE, rounding=ROUND_HALF_EVEN)


def _payload(report: ImpactReport) -> dict:
    """Everything the result consists of (the label too, so lowering it is detected). The id and the hash itself are
    derived from it."""
    data = report.model_dump(mode="json")
    for k in ("id", "result_hash"):
        data.pop(k)
    return data


def result_hash_of(report: ImpactReport) -> str:
    text = json.dumps(_payload(report), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_result_hash(report: ImpactReport) -> bool:
    """True when the stored `result_hash` matches the report's content (detects edits after the fact)."""
    return report.result_hash == result_hash_of(report)


def _compile(rule: dict, what: str) -> CompiledRule:
    try:
        return validate_rule(rule)
    except ValueError as e:  # includes pydantic's ValidationError
        raise errors.SchemaFailure(f"{what} rule is not valid: {e}") from e


class Backtester:
    def __init__(self, snapshots: ParquetSnapshotStore, *, registry=None, config: GuardrailConfig | None = None,
                 audit=None, clock: Callable[[], datetime] | None = None,
                 allow_unpinned_synthetic: bool = False,
                 cross_check_max_records: int = 50_000, cross_check_max_work: int = 10_000_000) -> None:
        self.snapshots = snapshots
        self.registry = registry
        # TESTS ONLY: production wiring never sets this. Without a registry nothing outside meta.json vouches for the
        # `synthetic` claim, so by default a run without a registry is refused; with this flag synthetic data may run.
        self.allow_unpinned_synthetic = allow_unpinned_synthetic
        self.config = config or GuardrailConfig()
        self.audit = audit
        self.cross_check_max_records = cross_check_max_records
        # Upper bound on the Python evaluator's inner-loop steps (see `_cross_check_work`). Unlike the record limit it
        # is NOT part of the engine version: it never changes a report, it only refuses a run (a report either
        # exists with the same content or is not produced at all).
        self.cross_check_max_work = cross_check_max_work
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def engine_version(self) -> str:
        """What produced the numbers: engine and library versions, plus the guardrail thresholds that decide the
        flags, so the pinned triple (rule hash, snapshot hash, engine version) reproduces the whole report."""
        c = self.config
        # the cross-check limit decides whether NOT_CROSS_CHECKED is in the report, so it is part of what is pinned
        fingerprint = hashlib.sha256(
            f"{c.volume_multiple}|{c.segment_skew}|{c.min_segment_records}|{self.cross_check_max_records}".encode())
        return f"{ENGINE_VERSION}/guardrails-{fingerprint.hexdigest()[:8]}"

    # ---- by reference (the RuleService.backtest shape) ---------------------------------------------------------
    def backtest(self, ref: RuleRef, snapshot_id: str, current: RuleRef | None = None,
                 case_id: str | None = None) -> ImpactReport:
        if self.registry is None:
            raise ValueError("a registry is needed to backtest by reference; use run() with the rule content")
        rule = self._pinned(ref)
        cur = self._pinned(current) if current is not None else None
        return self.run(rule, snapshot_id, current=cur, case_id=case_id)

    def _pinned(self, ref: RuleRef) -> dict:
        rule = self.registry.get_rule_version(ref)
        if rule_hash(rule) != ref.rule_hash:
            raise errors.Conflict(f"rule content does not match the pinned hash {ref.rule_hash}")
        return rule

    def _check_pin(self, meta) -> None:
        """The registry, not the snapshot's own meta.json, says what the snapshot is (owner decision 2026-12-10). With a
        registry the snapshot must be pinned and meta.json must agree on hash, label and synthetic flag. Without one
        is refused unless a test opts in with `allow_unpinned_synthetic` (and then only synthetic data runs)."""
        if self.registry is None:
            if not (self.allow_unpinned_synthetic and meta.synthetic):
                raise errors.PolicyViolation(
                    f"snapshot {meta.id}: a backtest needs a registry that holds the snapshot's pin")
            return
        try:
            pin = self.registry.get_snapshot_pin(meta.id)
        except errors.NotFound:
            raise errors.PolicyViolation(f"snapshot {meta.id} has no pin in the registry; pin it first") from None
        if ((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)
                != (meta.hash, meta.label, meta.synthetic, meta.expires_at)):
            raise errors.PolicyViolation(
                f"snapshot {meta.id}: its metadata disagrees with the registry pin "
                "(hash, label, synthetic flag or expiry)")

    # ---- the run ---------------------------------------------------------------------------------------------
    def run(self, rule: dict, snapshot_id: str, *, current: dict | None = None,
            case_id: str | None = None) -> ImpactReport:
        compiled = _compile(rule, "new")
        compiled_cur = _compile(current, "current") if current is not None else None

        # ONE verified read: the metadata reported below is the metadata the data was checked against
        meta_obj, table = self.snapshots.load_full_verified(snapshot_id)
        self._check_pin(meta_obj)
        meta = meta_obj.to_dict()
        if meta_obj.expires_at is not None and self._clock() >= meta_obj.expires_at:
            raise errors.PolicyViolation(f"snapshot {meta['id']} has expired; recreate it before backtesting")
        needed = set(required_fields(compiled)) | (set(required_fields(compiled_cur)) if compiled_cur else set())
        assert_backtestable(needed, meta["fields"])
        for c in (compiled, compiled_cur):
            if c is not None:
                assert_no_masked_identifier_tests(c, meta["masked_fields"])

        records = table.num_rows  # from the data, never from the metadata
        cross_checked = records <= self.cross_check_max_records
        with closing(_sandboxed_connection()) as con:
            con.register("src", table)
            con.execute("CREATE TABLE txns AS SELECT * FROM src")
            if cross_checked:
                self._assert_cross_check_affordable(con, records, compiled, compiled_cur)
            fires = self._fires(con, compiled, "fires_new", table if cross_checked else None)
            cur_fires = None
            if compiled_cur is not None:
                cur_fires = self._fires(con, compiled_cur, "fires_cur", table if cross_checked else None)
            segments = self._segments(con, meta["fields"])
            alerts = self._alerts(con, meta["fields"], has_current=compiled_cur is not None)

        delta = None
        if compiled_cur is not None:
            delta = FireDelta(current_rule_hash=rule_hash(compiled_cur), fires_delta=fires - cur_fires,
                              fire_rate_delta=_rate(fires, records) - _rate(cur_fires, records))
        flags = evaluate_guardrails(records=records, fires=fires, segments=segments, baseline_fires=cur_fires,
                                    config=self.config)
        if not cross_checked:  # visible in the report (and its hash): only DuckDB produced this result
            flags = sorted({*flags, NOT_CROSS_CHECKED})
        label = max(Label.INTERNAL, Label.parse(meta["label"]))  # a rule is INTERNAL; the data can raise it
        report = self._seal(rule_hash(compiled), meta, records, fires, delta, segments, alerts, flags, label)
        if self.audit is not None:
            self._audit(report, case_id)
        return report

    # ---- steps ----------------------------------------------------------------------------------------------
    def _assert_cross_check_affordable(self, con, records: int, *rules: CompiledRule | None) -> None:
        """Refuse, with a clear error, a run whose Python cross-check would take too long. The reference evaluator
        scans a whole group for every record, so an aggregate costs the sum over groups of (rows in group)^2: one
        customer with 50,000 transactions is 2.5 billion steps. Nothing is truncated or skipped quietly."""
        work, biggest = 0, 0
        for c in rules:
            if c is None:
                continue
            agg = c.rule.aggregate
            if agg is None:
                work += records
                continue
            cols = ", ".join(FIELDS[g].column for g in agg.group_by)
            steps, largest = con.execute(
                f"SELECT coalesce(sum(n * n), 0), coalesce(max(n), 0) FROM "
                f"(SELECT count(*)::BIGINT AS n FROM txns GROUP BY {cols})").fetchone()
            work += int(steps)
            biggest = max(biggest, int(largest))
        if work > self.cross_check_max_work:
            raise errors.PolicyViolation(
                f"the Python cross-check would need about {work:,} steps (limit {self.cross_check_max_work:,}; "
                f"largest group {biggest:,} rows). Nothing was run. Either raise cross_check_max_work, or set "
                f"cross_check_max_records below {records:,} so DuckDB alone runs it and the report is "
                f"flagged {NOT_CROSS_CHECKED}")

    def _fires(self, con, compiled: CompiledRule, name: str, cross_check_table) -> int:
        con.execute(f"CREATE TEMP TABLE {name} AS {compile_to_sql(compiled)}")
        if cross_check_table is not None:
            by_col = {f.column: f.name for f in FIELDS.values()}
            py_records = [{by_col[c]: v for c, v in row.items()} for row in cross_check_table.to_pylist()]
            sql_res = {tid: bool(f) for tid, f in con.execute(f"SELECT txn_id, fires FROM {name}").fetchall()}
            py_res = evaluate_rule(compiled, py_records)
            if sql_res != py_res:
                bad = sum(1 for k in sql_res if sql_res[k] != py_res.get(k))
                raise errors.EvaluatorMismatch(f"the SQL and Python evaluators disagree on {bad} row(s)")
        return int(con.execute(f"SELECT count(*) FILTER (WHERE fires) FROM {name}").fetchone()[0])

    def _segments(self, con, available: list[str]) -> list[SegmentStat]:
        if "customer.segment" not in available:
            return []
        rows = con.execute(
            "SELECT t.customer_segment, count(*), count(*) FILTER (WHERE f.fires) FROM txns t "
            "JOIN fires_new f ON f.txn_id = t.txn_id WHERE t.customer_segment IS NOT NULL "
            "GROUP BY 1 ORDER BY 1").fetchall()
        return [SegmentStat(segment=s, records=int(n), fires=int(k), fire_rate=_rate(int(k), int(n)))
                for s, n, k in rows]

    def _alerts(self, con, available: list[str], *, has_current: bool) -> list[MaskedAlert]:
        shown = {key: FIELDS[name].column for key, name in _SAMPLE_FIELDS.items() if name in available}
        cols = "".join(f", t.{c}" for c in shown.values())
        join = "LEFT JOIN fires_cur c ON c.txn_id = n.txn_id " if has_current else ""
        where = "n.fires AND NOT COALESCE(c.fires, FALSE)" if has_current else "n.fires"
        order = "t.txn_amount DESC NULLS LAST, n.txn_id" if "txn.amount" in available else "n.txn_id"
        rows = con.execute(f"SELECT n.txn_id{cols} FROM fires_new n JOIN txns t ON t.txn_id = n.txn_id {join}"
                           f"WHERE {where} ORDER BY {order} LIMIT {MAX_SAMPLES}").fetchall()
        out = []
        for row in rows:
            values = {key: (format(v, "f") if isinstance(v, Decimal) else v)
                      for key, v in zip(shown, row[1:], strict=True) if v is not None}
            out.append(MaskedAlert(record_ref=row[0], fields=values))
        return out

    def _seal(self, rhash, meta, records, fires, delta, segments, alerts, flags, label) -> ImpactReport:
        def build(report_id: str, digest: str) -> ImpactReport:
            return ImpactReport(
                id=report_id, rule_hash=rhash, snapshot_id=meta["id"], snapshot_hash=meta["hash"],
                engine_version=self.engine_version, records=records, fires=fires, fire_rate=_rate(fires, records),
                delta_vs_current=delta, by_segment=segments, top_new_alerts=alerts, guardrail_flags=flags,
                result_hash=digest, label=label)

        digest = result_hash_of(build(_PLACEHOLDER_ID, _PLACEHOLDER_HASH))
        return build(f"impact:{uuid.uuid5(_IMPACT_NAMESPACE, digest)}", digest)

    def _audit(self, report: ImpactReport, case_id: str | None) -> None:
        self.audit.append(AuditEvent(
            ts=self._clock(), actor="backtest-service", actor_role="system", case_id=case_id,
            action="backtest.completed", object_ref=report.id, after_hash=report.result_hash,
            detail={"rule_hash": report.rule_hash, "snapshot_hash": report.snapshot_hash,
                    "snapshot_id": report.snapshot_id, "engine_version": report.engine_version,
                    "records": report.records, "fires": report.fires, "flag_count": len(report.guardrail_flags)}))
