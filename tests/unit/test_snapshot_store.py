"""P2.3: snapshot store. Parquet on disk, masked identifiers, a content hash that detects any change."""
from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from data.generator import generate
from services.contracts import errors
from services.contracts.protocols import SnapshotStore
from services.registry.labels import Label
from services.rules.snapshot import ParquetSnapshotStore, SnapshotMeta, meta_hash
from tests.helpers import rec

KEY = b"unit-test-masking-key-0123456789"
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path):
    return ParquetSnapshotStore(tmp_path / "snaps", clock=lambda: NOW)


def sample(n=200, seed=3):
    return generate(n, seed=seed)


def test_store_satisfies_the_snapshot_protocol(store):
    assert isinstance(store, SnapshotStore)


def test_create_returns_meta_with_hash_count_masking_and_fields(store):
    meta = store.create("s1", sample(), masking_key=KEY, masking_key_id="k1")
    assert isinstance(meta, SnapshotMeta)
    assert meta.id == "snapshot:s1" and meta.records == 200
    assert meta.hash.startswith("sha256:") and len(meta.hash) == 71
    assert meta.masking == "pseudonymised" and meta.masking_key_id == "k1"
    assert set(meta.masked_fields) == {"txn.id", "customer_id", "account_id"}
    assert "txn.amount" in meta.fields and "customer.segment" in meta.fields
    assert store.list() == ["snapshot:s1"]
    as_dict = store.meta("s1")
    assert as_dict["hash"] == meta.hash and as_dict["records"] == 200
    assert as_dict["label"] == "RESTRICTED"  # real rows stay RESTRICTED (spec 5.1)
    assert store.meta("snapshot:s1") == as_dict  # the bare key and the full id name the same snapshot


def test_identifiers_are_masked_and_the_secret_is_never_stored(store, tmp_path):
    rows = sample()
    store.create("s1", rows, masking_key=KEY, masking_key_id="k1")
    table = store.load("s1")
    originals = {r["customer_id"] for r in rows} | {r["account_id"] for r in rows} | {r["txn.id"] for r in rows}
    masked = set(table.column("customer_id").to_pylist()) | set(table.column("account_id").to_pylist())
    masked |= set(table.column("txn_id").to_pylist())
    assert masked.isdisjoint(originals)
    raw = b"".join(p.read_bytes() for p in (tmp_path / "snaps").rglob("*") if p.is_file())
    assert KEY not in raw
    for original in list(originals)[:20]:
        assert original.encode() not in raw


def test_masking_keeps_equality_so_grouping_and_windows_still_work(store):
    rows = [rec(1, "2027-01-02 10:00", cust="C1"), rec(2, "2027-01-02 11:00", cust="C1"),
            rec(3, "2027-01-02 12:00", cust="C2")]
    store.create("s1", rows, masking_key=KEY, masking_key_id="k1")
    cust = store.load("s1").column("customer_id").to_pylist()
    assert len(set(cust)) == 2 and sorted(cust.count(c) for c in set(cust)) == [1, 2]


def test_masking_depends_on_the_key_and_is_stable_for_one_key(store):
    rows = sample(50)
    a = store.create("a", rows, masking_key=KEY, masking_key_id="k1")
    b = store.create("b", rows, masking_key=KEY, masking_key_id="k1")
    c = store.create("c", rows, masking_key=b"another-masking-key-0123456789!", masking_key_id="k2")
    assert a.hash == b.hash and a.hash != c.hash


def test_hash_is_identical_for_any_input_order_and_across_stores(tmp_path):
    rows = sample(300)
    shuffled = list(rows)
    random.Random(9).shuffle(shuffled)
    h1 = ParquetSnapshotStore(tmp_path / "x").create("s", rows, masking_key=KEY, masking_key_id="k").hash
    h2 = ParquetSnapshotStore(tmp_path / "y").create("s", shuffled, masking_key=KEY, masking_key_id="k").hash
    assert h1 == h2


def test_any_change_to_the_data_changes_the_hash(store):
    rows = sample(100)
    base = store.create("base", rows, masking_key=KEY, masking_key_id="k").hash
    for i, mutate in enumerate([
        lambda r: r.update({"txn.amount": (r["txn.amount"] or Decimal(0)) + Decimal("0.01")}),
        lambda r: r.update({"txn.ts": r["txn.ts"] + timedelta(seconds=1)}),
        lambda r: r.update({"txn.type": "wire" if r["txn.type"] != "wire" else "card"}),
        lambda r: r.update({"customer.segment": "corp" if r["customer.segment"] != "corp" else "sme"}),
    ]):
        changed = [dict(r) for r in rows]
        mutate(changed[40])
        assert store.create(f"m{i}", changed, masking_key=KEY, masking_key_id="k").hash != base, i
    assert store.create("fewer", rows[:-1], masking_key=KEY, masking_key_id="k").hash != base


def test_values_survive_the_round_trip_exactly_no_floats(store):
    rows = [rec(1, "2027-01-02 10:00:00", amount="10000.01"), rec(2, "2027-01-02 10:00:01", amount=None)]
    store.create("s", rows, masking_key=KEY, masking_key_id="k")
    out = store.records("s")
    amounts = {r["txn.amount"] for r in out}
    assert amounts == {Decimal("10000.01"), None}
    assert all(isinstance(r["txn.ts"], datetime) for r in out)
    assert [r["txn.ts"] for r in out] == sorted(r["txn.ts"] for r in out)


def test_tampering_with_the_parquet_file_is_detected_on_load(store, tmp_path):
    store.create("s", sample(100), masking_key=KEY, masking_key_id="k")
    path = tmp_path / "snaps" / "s" / "data.parquet"
    table = pq.read_table(path)
    amounts = table.column("txn_amount").to_pylist()
    amounts[3] = (amounts[3] or Decimal(0)) + Decimal("1.00")
    tampered = table.set_column(table.schema.get_field_index("txn_amount"), "txn_amount",
                                pa.array(amounts, type=pa.decimal128(18, 2)))
    pq.write_table(tampered, path)
    with pytest.raises(errors.SchemaFailure, match="hash"):
        store.load("s")
    assert store._load_unverified("s").num_rows == 100  # private: only tests and repair tools may skip verification
    assert not hasattr(store, "load_unverified")


def test_snapshots_are_immutable(store):
    rows = sample(50)
    first = store.create("s", rows, masking_key=KEY, masking_key_id="k")
    again = store.create("s", rows, masking_key=KEY, masking_key_id="k")  # same content: idempotent
    assert again.hash == first.hash and store.list() == ["snapshot:s"]
    with pytest.raises(errors.Conflict):
        store.create("s", rows[:-1], masking_key=KEY, masking_key_id="k")
    assert store.meta("s")["hash"] == first.hash


def test_real_data_must_be_masked_and_the_key_must_be_strong(store):
    with pytest.raises(errors.PolicyViolation, match="mask"):
        store.create("raw", sample(10), masking="none")  # not declared synthetic
    with pytest.raises(ValueError, match="key"):
        store.create("weak", sample(10), masking_key=b"short", masking_key_id="k")
    with pytest.raises(ValueError, match="masking_key_id"):
        store.create("noid", sample(10), masking_key=KEY)
    meta = store.create("synth", sample(10), masking="none", synthetic=True)
    assert meta.masking == "none" and meta.synthetic and meta.masked_fields == [] and meta.label == Label.PUBLIC
    assert store.load("synth").column("customer_id").to_pylist()[0].startswith("C")  # untouched


def test_bad_records_are_rejected(store):
    ok = rec(1, "2027-01-02 10:00")
    for bad, why in [
        ({**ok, "txn.type": None}, "null"),
        ({**ok, "txn.type": "café"}, "ascii"),
        ({**ok, "txn.amount": Decimal("1e15")}, "amount"),
        ({**ok, "txn.amount": 12.5}, "float"),
        ({**ok, "account.age_days": 10**13}, "integer"),
    ]:
        with pytest.raises(errors.SchemaFailure):
            store.create("bad", [bad], masking_key=KEY, masking_key_id="k")
        assert store.list() == [], why
    with pytest.raises(errors.SchemaFailure, match="duplicate"):
        store.create("dup", [ok, dict(ok)], masking_key=KEY, masking_key_id="k")
    with pytest.raises(ValueError, match="no records"):
        store.create("empty", [], masking_key=KEY, masking_key_id="k")


def test_a_snapshot_may_lack_fields_and_says_which(store):
    rows = [{k: v for k, v in rec(i, f"2027-01-02 1{i}:00").items() if k != "customer.risk" and k != "txn.country"}
            for i in range(3)]
    meta = store.create("partial", rows, masking_key=KEY, masking_key_id="k")
    assert "customer.risk" not in meta.fields and "txn.country" not in meta.fields and "txn.amount" in meta.fields
    full = store.load_full("partial")  # all DSL columns present, the missing ones all NULL
    assert full.column("customer_risk").to_pylist() == [None] * 3
    with pytest.raises(errors.SchemaFailure, match="txn.id"):
        store.create("noid", [{k: v for k, v in rec(1, "2027-01-02 10:00").items() if k != "txn.id"}],
                     masking_key=KEY, masking_key_id="k")


def test_expiry_and_lookup_errors(store):
    store.create("s", sample(10), masking_key=KEY, masking_key_id="k", expires_at=NOW + timedelta(days=30))
    assert not store.is_expired("s", NOW) and store.is_expired("s", NOW + timedelta(days=31))
    with pytest.raises(errors.NotFound):
        store.meta("missing")
    with pytest.raises(errors.NotFound):
        store.load("missing")
    with pytest.raises(errors.SchemaFailure):
        store.meta("../etc/passwd")  # a snapshot id is a plain name, never a path
    with pytest.raises(errors.SchemaFailure):
        store.create("bad id", sample(5), masking_key=KEY, masking_key_id="k")


def test_real_data_is_restricted_and_the_label_can_only_go_up(store):
    low = store.create("low", sample(20), masking_key=KEY, masking_key_id="k", label=Label.PUBLIC)
    assert low.label == Label.RESTRICTED  # a caller cannot lower the floor for real data
    syn = store.create("syn", sample(20), masking="none", synthetic=True)
    assert syn.label == Label.PUBLIC
    syn2 = store.create("syn2", sample(20), masking="none", synthetic=True, label=Label.INTERNAL)
    assert syn2.label == Label.INTERNAL


def test_a_second_create_with_other_settings_is_a_conflict_not_a_silent_no_op(store):
    rows = sample(30)
    store.create("s", rows, masking="none", synthetic=True)
    for changed in ({"label": Label.RESTRICTED}, {"expires_at": NOW + timedelta(days=1)}):
        with pytest.raises(errors.Conflict):
            store.create("s", rows, masking="none", synthetic=True, **changed)
    assert store.meta("s")["label"] == "PUBLIC"
    store.create("m", rows, masking_key=KEY, masking_key_id="k1")
    with pytest.raises(errors.Conflict):  # another key id is another dataset, even if the data happened to match
        store.create("m", rows, masking_key=KEY, masking_key_id="k2")


def edit_meta(tmp_path, key, **changes):
    path = tmp_path / "snaps" / key / "meta.json"
    data = json.loads(path.read_text())
    data.update(changes)
    path.write_text(json.dumps(data))
    return path, data


def test_edited_metadata_is_detected(store, tmp_path):
    store.create("s", sample(40), masking_key=KEY, masking_key_id="k")
    edit_meta(tmp_path, "s", label="PUBLIC")  # lowering the label by editing the file
    with pytest.raises(errors.SchemaFailure, match="meta hash"):
        store.meta("s")


def test_metadata_that_disagrees_with_the_data_is_refused_even_if_its_own_hash_is_fixed(store, tmp_path):
    rows = [{k: v for k, v in rec(i, f"2027-01-02 1{i}:00").items() if k != "customer.risk"} for i in range(3)]
    store.create("s", rows, masking_key=KEY, masking_key_id="k")
    path = tmp_path / "snaps" / "s" / "meta.json"
    data = json.loads(path.read_text())
    data["fields"] = [*data["fields"], "customer.risk"]  # claims a field the data does not have
    data["meta_hash"] = meta_hash({k: v for k, v in data.items() if k != "meta_hash"})
    path.write_text(json.dumps(data))
    with pytest.raises(errors.SchemaFailure, match="columns or types"):
        store.load("s")
    data["fields"].remove("customer.risk")
    data["records"] = 10**9  # claims more rows than there are
    data["meta_hash"] = meta_hash({k: v for k, v in data.items() if k != "meta_hash"})
    path.write_text(json.dumps(data))
    with pytest.raises(errors.SchemaFailure, match="row count"):
        store.load("s")


def test_a_column_rewritten_with_another_type_is_refused(store, tmp_path):
    store.create("s", sample(30), masking_key=KEY, masking_key_id="k")
    path = tmp_path / "snaps" / "s" / "data.parquet"
    table = pq.read_table(path)
    idx = table.schema.get_field_index("txn_amount")
    as_text = pa.array([None if v is None else format(v, "f") for v in table.column("txn_amount").to_pylist()])
    pq.write_table(table.set_column(idx, "txn_amount", as_text), path)  # same text values, different type
    with pytest.raises(errors.SchemaFailure, match="columns or types"):
        store.load("s")


def test_the_content_hash_covers_column_types(store):
    from services.rules.snapshot import content_hash

    amounts = pa.table({"x": pa.array([Decimal("1.00")], type=pa.decimal128(18, 2))})
    as_text = pa.table({"x": pa.array(["1.00"])})
    assert content_hash(amounts) != content_hash(as_text)


def test_error_messages_never_contain_row_values_or_identifiers(store):
    bad = rec(1, "2027-01-02 10:00") | {"txn.id": "REAL-TXN-123456", "customer_id": "CUST-SECRET-1", "txn.type": None}
    with pytest.raises(errors.SchemaFailure) as e:
        store.create("s", [bad], masking_key=KEY, masking_key_id="k")
    assert "REAL-TXN" not in str(e.value) and "SECRET" not in str(e.value) and "row 0" in str(e.value)
    for field, value in [("txn.amount", Decimal("1e12")), ("account.age_days", 10**13), ("txn.currency", "caf\u00e9")]:
        with pytest.raises(errors.SchemaFailure) as e:
            row = rec(1, "2027-01-02 10:00") | {field: value}
            store.create("s2", [row], masking_key=KEY, masking_key_id="k")
        assert str(value) not in str(e.value)


def test_segment_names_amounts_and_keys_are_validated(store):
    for bad in ("Retail Banking", "x" * 33, "re/tail", ""):
        with pytest.raises(errors.SchemaFailure, match="segment"):
            store.create("seg", [rec(1, "2027-01-02 10:00", **{"customer__segment": bad})], masking_key=KEY,
                         masking_key_id="k")
    with pytest.raises(errors.SchemaFailure, match="bool"):
        store.create("b", [rec(1, "2027-01-02 10:00") | {"txn.amount": True}], masking_key=KEY, masking_key_id="k")
    with pytest.raises(ValueError, match="variety"):
        store.create("weak", sample(5), masking_key=b"\x00" * 32, masking_key_id="k")
    with pytest.raises(errors.SchemaFailure, match="at most"):
        store.create("x" * 65, sample(5), masking_key=KEY, masking_key_id="k")


def test_temporary_and_half_written_directories_are_never_snapshots(store, tmp_path):
    store.create("good", sample(10), masking_key=KEY, masking_key_id="k")
    stray = tmp_path / "snaps" / ".tmp-crashed"
    stray.mkdir()
    (stray / "meta.json").write_text("{}")  # a crash left a complete-looking temporary directory behind
    half = tmp_path / "snaps" / "half"
    half.mkdir()
    (half / "data.parquet").write_bytes(b"not a snapshot")  # data but no meta.json: never published
    assert store.list() == ["snapshot:good"]
    with pytest.raises(errors.NotFound):
        store.meta("half")


def test_a_short_masking_key_is_refused_even_with_variety(store):
    with pytest.raises(ValueError):
        store.create("short", sample(), masking_key=b"abcdefghij", masking_key_id="k")  # 10 distinct bytes, too short


# ---- hardening found by the security review at the P2 gate -----------------------------------------------------------
def _rewrite_meta(store, name, **changes):
    """Edit meta.json the way a forger would: change fields, then recompute the meta hash."""
    path = store.root / name / "meta.json"
    d = json.loads(path.read_text())
    d.pop("meta_hash")
    d.update(changes)
    d["meta_hash"] = meta_hash({k: v for k, v in d.items()})
    path.write_text(json.dumps(d))


@pytest.mark.parametrize("changes", [
    {"synthetic": True, "label": "PUBLIC", "masking": "none", "masked_fields": []},  # not even "synthetic": see below
    {"label": "INTERNAL"},
    {"masking": "none", "masked_fields": []},
    {"masking": "none"},
    {"masked_fields": ["txn.id"]},
    {"masking_key_id": None},
])
def test_real_data_loses_its_protection_only_with_a_forged_synthetic_flag(store, changes):
    store.create("real", sample(20), masking_key=KEY, masking_key_id="k")
    _rewrite_meta(store, "real", **changes)
    if changes.get("synthetic"):
        # a re-hashed forgery of the synthetic flag itself cannot be told from a real synthetic snapshot by the
        # file alone: that is the open P1.3 item (pin id -> (hash, label, synthetic) outside the file)
        store.meta("snapshot:real")
    else:
        with pytest.raises(errors.SchemaFailure):
            store.meta("snapshot:real")
        with pytest.raises(errors.SchemaFailure):
            store.load("snapshot:real")


def test_expiry_and_extras_are_covered_by_the_meta_hash(store):
    store.create("e", sample(20), masking_key=KEY, masking_key_id="k", expires_at=NOW + timedelta(days=1))
    path = store.root / "e" / "meta.json"
    d = json.loads(path.read_text())
    d["expires_at"] = None  # extend retention forever without recomputing anything
    path.write_text(json.dumps(d))
    with pytest.raises(errors.SchemaFailure):
        store.meta("snapshot:e")
    d = json.loads(path.read_text())
    d["expires_at"] = (NOW + timedelta(days=1)).isoformat()
    d["extra"] = {"note": "x"}
    path.write_text(json.dumps(d))
    with pytest.raises(errors.SchemaFailure):
        store.meta("snapshot:e")


def test_meta_with_unknown_keys_or_huge_size_is_a_schema_failure_not_a_crash(store):
    store.create("k", sample(20), masking_key=KEY, masking_key_id="k")
    path = store.root / "k" / "meta.json"
    d = json.loads(path.read_text())
    d.pop("meta_hash")
    d["surprise"] = 1
    d["meta_hash"] = meta_hash(d)
    path.write_text(json.dumps(d))
    with pytest.raises(errors.SchemaFailure):
        store.meta("snapshot:k")
    path.write_text(" " * 1_100_000)
    with pytest.raises(errors.SchemaFailure, match="too large"):
        store.meta("snapshot:k")


def test_an_overlong_id_is_refused_without_being_echoed(store):
    with pytest.raises(errors.SchemaFailure) as e:
        store.meta("snapshot:" + "!" * 5000)  # invalid characters: the parser would echo them
    assert "!!!!" not in str(e.value) and len(str(e.value)) < 200


def test_a_non_numeric_amount_string_is_a_schema_failure(store):
    rows = sample(5)
    rows[2] = {**rows[2], "txn.amount": "not-a-number"}
    with pytest.raises(errors.SchemaFailure) as e:
        store.create("bad", rows, masking_key=KEY, masking_key_id="k")
    assert "not-a-number" not in str(e.value)
