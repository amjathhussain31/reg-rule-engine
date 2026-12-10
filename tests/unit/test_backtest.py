"""P2.4: backtest service. Ground truth on hand-built data, hash-identical reruns, masked samples, pinned results."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from data.generator import generate
from services.contracts import errors
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.models import ImpactReport, RuleRef, SnapshotPin
from services.registry.labels import Label
from services.rules import backtest as bt
from services.rules.backtest import Backtester, verify_result_hash
from services.rules.dsl.canonical import rule_hash
from services.rules.snapshot import ParquetSnapshotStore
from tests.helpers import make_rule, rec

KEY = b"unit-test-masking-key-0123456789"
NOW = datetime(2027, 1, 20, tzinfo=UTC)
PLAIN = {"scope": None, "aggregate": None}


def plain_rule(threshold=10000, **kw):
    return make_rule(when=f"txn.type == 'cash_deposit' && txn.amount >= {threshold}", **PLAIN, **kw)


def ground_truth_records():
    rows = []
    amounts = ["9999.99", "10000.00", "10000.01", "250000.00", "50.00", "20000.00", "15000.00", "10000.00"]
    segs = ["retail", "retail", "sme", "sme", "corp", "corp", "retail", "sme"]
    for i, (amt, seg) in enumerate(zip(amounts, segs, strict=True)):
        rows.append(rec(i, f"2027-01-0{2 + i % 3} 10:{i:02d}:00", amount=amt, cust=f"C{i}",
                        **{"customer__segment": seg}))
    rows.append(rec(8, "2026-12-31 23:59:59", amount="99999.00", cust="C8"))  # before the effective date
    rows.append(rec(9, "2027-01-02 09:00:00", amount="99999.00", cust="C9", **{"txn__type": "wire"}))  # wrong type
    return rows


class PinsFromStore:
    """TEST-ONLY (never copy into services/ or tools/). Stands in for the registry's snapshot pins: pins whatever
    the store says, so the tests of the backtest itself
    need no setup. The tests that are about pins (test_snapshot_pin.py) use a real registry and real pins."""

    def __init__(self, store):
        self.store = ParquetSnapshotStore(store.root)  # a second reader: the run's own reads stay countable

    def get_snapshot_pin(self, snapshot_id):
        m = self.store.meta(snapshot_id)
        return SnapshotPin(snapshot_id=snapshot_id, snapshot_hash=m["hash"], label=Label.parse(m["label"]),
                           synthetic=m["synthetic"],
                           expires_at=datetime.fromisoformat(m["expires_at"]) if m["expires_at"] else None)


def make_bt(store, **kw):
    kw.setdefault("registry", PinsFromStore(store))
    return Backtester(store, **kw)


@pytest.fixture
def env(tmp_path):
    store = ParquetSnapshotStore(tmp_path / "snaps", clock=lambda: NOW)
    store.create("gt", ground_truth_records(), masking_key=KEY, masking_key_id="k")
    return store, make_bt(store, clock=lambda: NOW)


def expected_fires(records, threshold):
    return {r["txn.id"] for r in records if r["txn.type"] == "cash_deposit" and r["txn.amount"] is not None
            and r["txn.amount"] >= threshold and r["txn.ts"] >= datetime(2027, 1, 1)}


def test_ground_truth_on_known_data(env):
    store, svc = env
    records = ground_truth_records()
    report = svc.run(plain_rule(), "gt")
    assert isinstance(report, ImpactReport)
    want = expected_fires(records, 10000)
    assert (report.records, report.fires) == (10, len(want)) and len(want) == 6
    assert report.fire_rate == Decimal("0.600000")
    by_seg = {s.segment: (s.records, s.fires) for s in report.by_segment}
    truth: dict[str, list[int]] = {}
    for r in records:
        t = truth.setdefault(r["customer.segment"], [0, 0])
        t[0] += 1
        t[1] += r["txn.id"] in want
    assert by_seg == {k: tuple(v) for k, v in truth.items()}
    assert [s.segment for s in report.by_segment] == sorted(by_seg)  # deterministic order
    assert report.delta_vs_current is None
    assert report.rule_hash == rule_hash(plain_rule()) and report.snapshot_id == "snapshot:gt"
    assert report.snapshot_hash == store.meta("gt")["hash"] and report.engine_version == svc.engine_version
    assert svc.engine_version.startswith(bt.ENGINE_VERSION + "/guardrails-")


def test_ground_truth_for_a_window_rule(tmp_path):
    rows = [
        rec(1, "2027-01-05 08:00:00", amount="600000.00", cust="C1"),
        rec(2, "2027-01-05 08:00:00", amount="600000.00", cust="C2"),
        rec(3, "2027-01-06 07:59:59", amount="500000.00", cust="C1"),  # C1: 1.1M inside 24h: fires
        rec(4, "2027-01-06 08:00:01", amount="500000.00", cust="C2"),  # C2: first deposit 24h and 1s ago: no fire
    ]
    store = ParquetSnapshotStore(tmp_path / "s")
    store.create("w", rows, masking_key=KEY, masking_key_id="k")
    rule = make_rule(scope=None)  # sum of cash deposits per customer over 24h at or above 1,000,000
    report = make_bt(store).run(rule, "w")
    assert (report.records, report.fires) == (4, 1)
    assert [a.fields["amount"] for a in report.top_new_alerts] == ["500000.00"]


def test_reruns_are_hash_identical_even_from_a_fresh_store_and_connection(tmp_path):
    rows = generate(1500, seed=11)
    results = []
    for i in range(2):
        store = ParquetSnapshotStore(tmp_path / f"s{i}")
        store.create("big", rows, masking_key=KEY, masking_key_id="k")
        rule = make_rule(scope={"segments": ["retail", "sme"]})
        results.append(make_bt(store).run(rule, "big", current=make_rule(scope=None, version=2)))
    a, b = results
    assert a.result_hash == b.result_hash and a.id == b.id
    assert a.model_dump_json() == b.model_dump_json()
    assert verify_result_hash(a) and verify_result_hash(b)


def test_the_result_hash_is_pinned_to_rule_snapshot_and_engine(env, monkeypatch):
    store, svc = env
    base = svc.run(plain_rule(), "gt")
    assert svc.run(plain_rule(20000), "gt").result_hash != base.result_hash  # another rule
    store.create("gt2", ground_truth_records()[:-1], masking_key=KEY, masking_key_id="k")
    assert svc.run(plain_rule(), "gt2").result_hash != base.result_hash  # another snapshot
    # cosmetic lifecycle changes do not change the rule hash, so they do not change the result either
    assert svc.run(plain_rule(version=9, status="approved"), "gt").result_hash == base.result_hash
    monkeypatch.setattr(bt, "ENGINE_VERSION", "dsl1.0/other-engine")
    other = svc.run(plain_rule(), "gt")
    assert other.result_hash != base.result_hash and other.engine_version.startswith("dsl1.0/other-engine/")


def test_verify_result_hash_detects_edits(env):
    _, svc = env
    report = svc.run(plain_rule(), "gt")
    assert verify_result_hash(report)
    assert not verify_result_hash(report.model_copy(update={"fires": report.fires + 1}))
    assert not verify_result_hash(report.model_copy(update={"snapshot_hash": "sha256:" + "0" * 64}))
    assert not verify_result_hash(report.model_copy(update={"guardrail_flags": ["ZERO_FIRES"]}))
    assert not verify_result_hash(report.model_copy(update={"label": Label.PUBLIC}))  # a lowered label is detected


def test_delta_versus_the_current_rule_and_new_alerts(env):
    _, svc = env
    report = svc.run(plain_rule(10000), "gt", current=plain_rule(20000))
    d = report.delta_vs_current
    assert d.current_rule_hash == rule_hash(plain_rule(20000))
    assert (report.fires, d.fires_delta) == (6, 6 - 2)  # >= 20000: only 250000.00 and 20000.00 (99999 is out of scope)
    assert d.fire_rate_delta == Decimal("0.400000")
    # the new alerts are the ones the current rule does not raise, biggest amount first
    assert [a.fields["amount"] for a in report.top_new_alerts] == ["15000.00", "10000.01", "10000.00", "10000.00"]


def test_sample_alerts_are_masked(env):
    store, svc = env
    report = svc.run(plain_rule(), "gt")
    originals = {r["txn.id"] for r in ground_truth_records()} | {r["customer_id"] for r in ground_truth_records()}
    text = report.model_dump_json()
    assert not any(o in text for o in originals)
    for alert in report.top_new_alerts:
        assert alert.record_ref in set(store.load("gt").column("txn_id").to_pylist())
        assert not {"customer_id", "account_id", "txn.id"} & set(alert.fields)
    assert len(report.top_new_alerts) <= bt.MAX_SAMPLES


def test_masking_does_not_change_the_result(tmp_path):
    rows = generate(2000, seed=5)
    store = ParquetSnapshotStore(tmp_path / "s")
    store.create("raw", rows, masking="none", synthetic=True)
    store.create("masked", rows, masking_key=KEY, masking_key_id="k")
    svc = make_bt(store)
    rule = make_rule(scope={"segments": ["retail", "sme"]}, aggregate={
        "fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": "2"})
    raw, masked = svc.run(rule, "raw"), svc.run(rule, "masked")
    assert raw.fires > 0 and (raw.records, raw.fires) == (masked.records, masked.fires)
    assert raw.by_segment == masked.by_segment
    assert raw.snapshot_hash != masked.snapshot_hash and raw.result_hash != masked.result_hash


def test_the_two_evaluators_must_agree(env, monkeypatch):
    _, svc = env
    monkeypatch.setattr(bt, "evaluate_rule", lambda c, recs: {r["txn.id"]: True for r in recs})
    with pytest.raises(errors.EvaluatorMismatch):
        svc.run(plain_rule(), "gt")
    skipped = make_bt(svc.snapshots, cross_check_max_records=5).run(plain_rule(), "gt")  # cross-check off
    assert skipped.fires == 6 and "NOT_CROSS_CHECKED" in skipped.guardrail_flags  # and the report says so
    monkeypatch.undo()
    assert "NOT_CROSS_CHECKED" not in svc.run(plain_rule(), "gt").guardrail_flags  # checked: no such flag


def test_unbacktestable_when_the_snapshot_lacks_a_field(tmp_path):
    rows = [{k: v for k, v in rec(i, "2027-01-02 10:00").items() if k != "customer.risk"} for i in range(1)]
    audit = InMemoryAuditLog()
    store = ParquetSnapshotStore(tmp_path / "s")
    store.create("nr", rows, masking_key=KEY, masking_key_id="k")
    svc = make_bt(store, audit=audit)
    with pytest.raises(errors.Unbacktestable, match="customer.risk"):
        svc.run(make_rule(when="customer.risk == 'high'", **PLAIN), "nr")
    with pytest.raises(errors.Unbacktestable, match="customer.risk"):  # the CURRENT rule counts too
        svc.run(plain_rule(), "nr", current=make_rule(when="customer.risk == 'high'", **PLAIN))
    assert audit.events == []  # nothing was recorded as completed
    assert svc.run(plain_rule(), "nr").records == 1  # a rule that only needs present fields still runs


def test_an_invalid_rule_is_a_schema_failure_not_a_crash(env):
    _, svc = env
    with pytest.raises(errors.SchemaFailure):
        svc.run({"dsl_version": "1.0"}, "gt")


def test_backtest_by_ref_checks_the_pinned_rule_hash(env):
    class Reg:
        def __init__(self, rule):
            self.rule = rule

        def get_rule_version(self, ref):
            return self.rule

        def get_snapshot_pin(self, snapshot_id):
            return PinsFromStore(store).get_snapshot_pin(snapshot_id)

    store, _ = env
    rule = plain_rule()
    good = RuleRef(rule_id=rule["id"], version=rule["version"], rule_hash=rule_hash(rule))
    svc = make_bt(store, registry=Reg(rule), clock=lambda: NOW)
    assert svc.backtest(good, "snapshot:gt").rule_hash == good.rule_hash
    bad = good.model_copy(update={"rule_hash": "sha256:" + "1" * 64})
    with pytest.raises(errors.Conflict, match="hash"):
        svc.backtest(bad, "gt")
    with pytest.raises(ValueError, match="registry"):
        Backtester(store).backtest(good, "gt")


def test_audit_event_and_label(env):
    store, _ = env
    audit = InMemoryAuditLog()
    svc = make_bt(store, audit=audit, clock=lambda: NOW)
    report = svc.run(plain_rule(), "gt", case_id="case-1")
    (event,) = audit.events
    assert event.action == "backtest.completed" and event.case_id == "case-1"
    assert event.object_ref == report.id and event.after_hash == report.result_hash and event.ts == NOW
    assert report.label == Label.RESTRICTED  # masked real data is still RESTRICTED until the owner decides otherwise
    store.create("syn", ground_truth_records(), masking="none", synthetic=True)
    assert svc.run(plain_rule(), "syn").label == Label.INTERNAL  # a rule is INTERNAL even over public data
    store.create("sec", ground_truth_records(), masking_key=KEY, masking_key_id="k", label=Label.RESTRICTED)
    assert svc.run(plain_rule(), "sec").label == Label.RESTRICTED  # the report inherits the higher label


def test_guardrail_flags_land_in_the_report(env):
    _, svc = env
    quiet = svc.run(plain_rule(10**9 // 100), "gt")  # nothing reaches 10,000,000
    assert quiet.fires == 0 and quiet.guardrail_flags == ["ZERO_FIRES"]
    loud = svc.run(plain_rule(10000), "gt", current=plain_rule(250000))  # baseline 1 fire, new rule 6
    assert "ALERT_VOLUME_EXCEEDS_BASELINE" in loud.guardrail_flags


def test_expired_snapshots_are_refused(tmp_path):
    from datetime import timedelta
    store = ParquetSnapshotStore(tmp_path / "s", clock=lambda: NOW)
    store.create("old", ground_truth_records(), masking_key=KEY, masking_key_id="k", expires_at=NOW + timedelta(days=1))
    with pytest.raises(errors.PolicyViolation, match="expired"):
        make_bt(store, clock=lambda: NOW + timedelta(days=2)).run(plain_rule(), "old")
    assert make_bt(store, clock=lambda: NOW).run(plain_rule(), "old").records == 10


def test_the_report_carries_no_floats(env):
    _, svc = env
    report = svc.run(plain_rule(), "gt", current=plain_rule(20000))
    parsed = json.loads(report.model_dump_json())

    def walk(v):
        assert not isinstance(v, float)
        for x in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else []):
            walk(x)

    walk(parsed)


def test_a_rule_that_tests_a_masked_identifier_is_unbacktestable_not_silently_wrong(tmp_path):
    rows = generate(300, seed=2)
    target = rows[0]["customer_id"]
    store = ParquetSnapshotStore(tmp_path / "s")
    store.create("raw", rows, masking="none", synthetic=True)
    store.create("masked", rows, masking_key=KEY, masking_key_id="k")
    svc = make_bt(store)
    for when in (f"customer_id == '{target}'", f"account_id == '{rows[0]['account_id']}'", "txn.id == 't0000000'",
                 f"customer_id in ['{target}']", "len(customer_id) == 6"):
        rule = make_rule(when=when, **PLAIN)
        assert svc.run(rule, "raw").fires >= 1, when  # on raw synthetic data the rule is answerable
        with pytest.raises(errors.Unbacktestable, match="masked identifier"):
            svc.run(rule, "masked")
        with pytest.raises(errors.Unbacktestable, match="masked identifier"):  # the current rule counts too
            svc.run(plain_rule(), "masked", current=rule)
    counting = make_rule(**{"scope": None, "when": "txn.type == 'wire'", "aggregate": {
        "fn": "count_distinct", "field": "account_id", "over": "7d", "window": "sliding",
        "group_by": ["customer_id"], "op": ">=", "value": "1"}})
    assert svc.run(counting, "masked").fires > 0  # grouping and counting identifiers is fine on tokens


def test_run_refuses_a_tampered_snapshot_and_a_lying_metadata(env, tmp_path):
    store, svc = env
    path = tmp_path / "snaps" / "gt" / "data.parquet"
    table = pq.read_table(path)
    amounts = table.column("txn_amount").to_pylist()
    amounts[0] = Decimal("123.45")  # (row 0 is not 123.45)
    pq.write_table(table.set_column(table.schema.get_field_index("txn_amount"), "txn_amount",
                                    pa.array(amounts, type=pa.decimal128(18, 2))), path)
    with pytest.raises(errors.SchemaFailure, match="hash"):
        svc.run(plain_rule(), "gt")


def test_rates_round_half_even_to_six_places(tmp_path):
    amounts = ["20000.00", "20000.00", "1.00"]
    rows = [rec(i, f"2027-01-0{2 + i} 10:00:00", amount=a, cust=f"C{i}") for i, a in enumerate(amounts)]
    store = ParquetSnapshotStore(tmp_path / "s")
    store.create("three", rows, masking_key=KEY, masking_key_id="k")
    report = make_bt(store).run(plain_rule(), "three")
    assert (report.records, report.fires) == (3, 2) and report.fire_rate == Decimal("0.666667")  # 2/3 rounds up


def test_equal_amounts_are_listed_in_a_fixed_order(env):
    _, svc = env
    alerts = svc.run(plain_rule(), "gt").top_new_alerts
    keyed = [(Decimal(a.fields["amount"]), a.record_ref) for a in alerts]
    assert keyed == sorted(keyed, key=lambda t: (-t[0], t[1]))


def test_the_guardrail_thresholds_are_part_of_what_pins_the_result(env):
    from services.rules.guardrails import GuardrailConfig

    store, svc = env
    other = make_bt(store, config=GuardrailConfig(volume_multiple=Decimal("10")), clock=lambda: NOW)
    a, b = svc.run(plain_rule(), "gt"), other.run(plain_rule(), "gt")
    assert svc.engine_version != other.engine_version and a.engine_version != b.engine_version
    assert a.result_hash != b.result_hash


def test_backtest_database_cannot_read_files_or_change_its_settings(tmp_path):
    from services.rules.backtest import _sandboxed_connection
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    con = _sandboxed_connection()
    try:
        with pytest.raises(duckdb.PermissionException):
            con.execute(f"SELECT * FROM read_csv('{secret}')").fetchall()
        with pytest.raises(duckdb.InvalidInputException):
            con.execute("SET memory_limit = '1GB'")  # any setting: the configuration is locked
        assert con.execute("SELECT 1").fetchone() == (1,)
    finally:
        con.close()


# ---- found by the invariant-guardian at the P2 gate ---------------------------------------------------------------
def test_the_cross_check_limit_is_part_of_the_pinned_engine_version(env):
    store, _ = env
    default = make_bt(store, clock=lambda: NOW)
    small = make_bt(store, clock=lambda: NOW, cross_check_max_records=5)
    assert default.engine_version != small.engine_version
    # same limit: same version; and the two limits really do give different reports under their own versions
    assert default.engine_version == make_bt(store, clock=lambda: NOW).engine_version
    r1 = default.run(plain_rule(), "snapshot:gt")
    r2 = small.run(plain_rule(), "snapshot:gt")
    assert r1.result_hash != r2.result_hash and r1.engine_version != r2.engine_version
    assert "NOT_CROSS_CHECKED" in r2.guardrail_flags and "NOT_CROSS_CHECKED" not in r1.guardrail_flags


def test_the_snapshot_metadata_is_read_once_per_run(env, monkeypatch):
    store, bt = env
    calls = []
    original = store._meta
    monkeypatch.setattr(store, "_meta", lambda sid: (calls.append(sid), original(sid))[1])
    bt.run(plain_rule(), "snapshot:gt")
    assert len(calls) == 1  # a swap between two reads can no longer pin a hash that the data did not match


def test_expiry_is_still_enforced_with_the_single_read(env):
    store, _ = env
    late = make_bt(store, clock=lambda: NOW + timedelta(days=4000))
    store.create("short", ground_truth_records(), masking_key=KEY, masking_key_id="k",
                 expires_at=NOW + timedelta(days=1))
    with pytest.raises(errors.PolicyViolation):
        late.run(plain_rule(), "snapshot:short")


def _one_big_group(tmp_path, n):
    rows = [rec(i, f"2027-01-02 10:{i % 60:02d}:00", amount="10.00", cust="C0") for i in range(n)]
    store = ParquetSnapshotStore(tmp_path / "big", clock=lambda: NOW)
    store.create("big", rows, masking_key=KEY, masking_key_id="k")
    return store


def _count_rule():
    return make_rule(scope=None, aggregate={
        "fn": "count", "over": "24h", "window": "sliding", "group_by": ["customer_id"], "op": ">=", "value": "2"})


def test_a_cross_check_that_would_take_too_long_is_refused_with_a_clear_error(tmp_path):
    store = _one_big_group(tmp_path, 200)  # one group of 200 rows: 40,000 steps
    with pytest.raises(errors.PolicyViolation) as e:
        make_bt(store, clock=lambda: NOW, cross_check_max_work=39_999).run(_count_rule(), "big")
    msg = str(e.value)
    assert "40,000" in msg and "39,999" in msg and "200" in msg  # the estimate, the limit, the largest group
    assert "cross_check_max_work" in msg and "cross_check_max_records" in msg  # and what the owner can do
    ok = make_bt(store, clock=lambda: NOW, cross_check_max_work=40_000).run(_count_rule(), "big")
    assert ok.records == 200 and "NOT_CROSS_CHECKED" not in ok.guardrail_flags  # exactly at the limit: runs


def test_the_work_limit_counts_squares_per_group_not_rows(tmp_path):
    rows = [rec(i, "2027-01-02 10:00:00", amount="10.00", cust=f"C{i % 100}") for i in range(200)]
    store = ParquetSnapshotStore(tmp_path / "many", clock=lambda: NOW)
    store.create("many", rows, masking_key=KEY, masking_key_id="k")
    # 100 groups of 2 rows = 400 steps, although one group of 200 rows would be 40,000
    make_bt(store, clock=lambda: NOW, cross_check_max_work=400).run(_count_rule(), "many")
    with pytest.raises(errors.PolicyViolation):
        make_bt(store, clock=lambda: NOW, cross_check_max_work=399).run(_count_rule(), "many")


def test_a_flat_rule_costs_one_step_per_row_and_the_current_rule_counts_too(tmp_path):
    store = _one_big_group(tmp_path, 200)
    make_bt(store, clock=lambda: NOW, cross_check_max_work=200).run(plain_rule(), "big")
    with pytest.raises(errors.PolicyViolation):
        make_bt(store, clock=lambda: NOW, cross_check_max_work=199).run(plain_rule(), "big")
    with pytest.raises(errors.PolicyViolation):  # new (flat, 200) + current (aggregate, 40,000)
        make_bt(store, clock=lambda: NOW, cross_check_max_work=40_000).run(
            plain_rule(), "big", current=_count_rule())


def test_the_work_limit_does_not_apply_when_the_cross_check_is_already_off(tmp_path):
    store = _one_big_group(tmp_path, 200)
    r = make_bt(store, clock=lambda: NOW, cross_check_max_records=10, cross_check_max_work=1).run(
        _count_rule(), "big")
    assert "NOT_CROSS_CHECKED" in r.guardrail_flags  # the flagged path stays the documented alternative


def test_the_work_limit_never_changes_a_report_or_the_engine_version(tmp_path):
    store = _one_big_group(tmp_path, 50)
    a = make_bt(store, clock=lambda: NOW, cross_check_max_work=10**9)
    b = make_bt(store, clock=lambda: NOW, cross_check_max_work=2_500)
    assert a.engine_version == b.engine_version
    assert a.run(_count_rule(), "big").result_hash == b.run(_count_rule(), "big").result_hash
