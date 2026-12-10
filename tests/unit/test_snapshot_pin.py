"""P1.3: the registry pins what a snapshot is (hash, label, synthetic flag); the backtester believes the pin, not the
snapshot's own meta.json. Also: malformed meta.json is a SchemaFailure (never a KeyError or ValueError)."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from services.contracts import errors
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import SnapshotPin
from services.registry.labels import Label
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore, _key, meta_hash
from tests.helpers import make_rule, rec

KEY = b"unit-test-masking-key-0123456789"
NOW = datetime(2027, 1, 20, tzinfo=UTC)
RULE = make_rule(when="txn.type == 'cash_deposit' && txn.amount >= 100", scope=None, aggregate=None)


def records():
    return [rec(i, f"2027-01-0{2 + i % 3} 10:{i:02d}:00", amount=str(50 * i), cust=f"C{i}") for i in range(8)]


@pytest.fixture
def store(tmp_path):
    return ParquetSnapshotStore(tmp_path / "snaps", clock=lambda: NOW)


def pin_of(store, sid, **override) -> SnapshotPin:
    m = store.meta(sid)
    base = dict(snapshot_id=sid, snapshot_hash=m["hash"], label=Label.parse(m["label"]), synthetic=m["synthetic"],
                expires_at=datetime.fromisoformat(m["expires_at"]) if m["expires_at"] else None)
    return SnapshotPin(**{**base, **override})


def rewrite_meta(store, sid, **changes):
    """What a forger can do: edit meta.json and recompute its own meta hash."""
    path = store._meta_path(_key(sid))
    d = json.loads(path.read_text())
    d.pop("meta_hash")
    d.update(changes)
    d["meta_hash"] = meta_hash(d)
    path.write_text(json.dumps(d))


def run(store, reg):
    return Backtester(store, registry=reg, clock=lambda: NOW).run(RULE, "snapshot:s")


def test_a_snapshot_with_no_pin_is_refused(store):
    store.create("s", records(), masking_key=KEY, masking_key_id="k")
    with pytest.raises(errors.PolicyViolation, match="no pin"):
        run(store, InMemoryRegistry())


def test_a_pinned_snapshot_runs(store):
    store.create("s", records(), masking_key=KEY, masking_key_id="k")
    reg = InMemoryRegistry()
    reg.put_snapshot_pin(pin_of(store, "snapshot:s"))
    assert run(store, reg).records == 8


def test_forged_synthetic_flag_with_a_recomputed_meta_hash_is_refused(store):
    store.create("s", records(), masking_key=KEY, masking_key_id="k")  # real data: RESTRICTED, not synthetic
    reg = InMemoryRegistry()
    reg.put_snapshot_pin(pin_of(store, "snapshot:s"))
    rewrite_meta(store, "snapshot:s", synthetic=True, label="PUBLIC")
    store.meta("snapshot:s")  # the forged file is internally consistent: the store alone cannot tell
    with pytest.raises(errors.PolicyViolation, match="disagrees with the registry pin"):
        run(store, reg)


@pytest.mark.parametrize("override", [{"snapshot_hash": "sha256:" + "2" * 64}, {"label": Label.RESTRICTED},
                                      {"synthetic": False, "label": Label.RESTRICTED}])
def test_any_difference_between_pin_and_metadata_is_refused_synthetic_data(store, override):
    store.create("s", records(), masking_key=KEY, masking_key_id="k", synthetic=True, label=Label.PUBLIC)
    reg = InMemoryRegistry()
    reg.put_snapshot_pin(pin_of(store, "snapshot:s", **override))
    with pytest.raises(errors.PolicyViolation, match="disagrees"):
        run(store, reg)


def test_real_data_pinned_as_synthetic_with_the_same_label_is_refused(store):
    """Only the synthetic flag differs (a synthetic snapshot may carry label RESTRICTED): it must still be caught."""
    store.create("s", records(), masking_key=KEY, masking_key_id="k")  # real: RESTRICTED, synthetic False
    reg = InMemoryRegistry()
    reg.put_snapshot_pin(pin_of(store, "snapshot:s", synthetic=True))
    with pytest.raises(errors.PolicyViolation, match="disagrees"):
        run(store, reg)


def test_without_a_registry_nothing_runs_unless_a_test_opts_in_and_then_only_synthetic_data(store):
    store.create("real", records(), masking_key=KEY, masking_key_id="k")
    store.create("s", records(), masking_key=KEY, masking_key_id="k", synthetic=True, label=Label.PUBLIC)
    for name in ("real", "s"):  # even a snapshot that CLAIMS to be synthetic: the claim is in the forgeable file
        with pytest.raises(errors.PolicyViolation, match="needs a registry"):
            Backtester(store, clock=lambda: NOW).run(RULE, f"snapshot:{name}")
    opted_in = Backtester(store, clock=lambda: NOW, allow_unpinned_synthetic=True)
    assert opted_in.run(RULE, "snapshot:s").records == 8
    with pytest.raises(errors.PolicyViolation, match="needs a registry"):
        opted_in.run(RULE, "snapshot:real")


def test_a_copied_snapshot_folder_does_not_pass_as_another_snapshot(store):
    import shutil
    store.create("a", records(), masking_key=KEY, masking_key_id="k")
    shutil.copytree(store.root / "a", store.root / "b")
    with pytest.raises(errors.SchemaFailure, match="different snapshot"):
        store.meta("snapshot:b")


def test_same_content_under_another_label_gives_equal_numbers_and_different_result_hashes(store):
    """Guardian S1: the result hash covers the snapshot id and the label, so any cache or uniqueness key on a result
    must include the label."""
    for name, label in (("a", Label.INTERNAL), ("b", Label.RESTRICTED)):
        store.create(name, records(), masking_key=KEY, masking_key_id="k", synthetic=True, label=label)
    reg = InMemoryRegistry()
    for name in ("a", "b"):
        reg.put_snapshot_pin(pin_of(store, f"snapshot:{name}"))
    bt = Backtester(store, registry=reg, clock=lambda: NOW)
    ra, rb = bt.run(RULE, "snapshot:a"), bt.run(RULE, "snapshot:b")
    assert (ra.records, ra.fires, ra.snapshot_hash) == (rb.records, rb.fires, rb.snapshot_hash)
    assert ra.label != rb.label and ra.result_hash != rb.result_hash


# ---- malformed meta.json (guardian S2, S3) --------------------------------------------------------------------
def meta_path(store):
    store.create("s", records(), masking_key=KEY, masking_key_id="k", synthetic=True, label=Label.PUBLIC)
    return store._meta_path(_key("snapshot:s"))


@pytest.mark.parametrize("changes", [
    {"synthetic": "yes"}, {"synthetic": 1}, {"masking": "weird"}, {"masking_key_id": "bad key!"},
    {"records": True}, {"records": -1}, {"fields": "txn.id"}, {"hash": 5}, {"extra": []}, {"format": "1"},
])
def test_a_wrongly_typed_field_is_a_schema_failure(store, changes):
    path = meta_path(store)
    rewrite_meta(store, "snapshot:s", **changes)
    assert path.exists()
    with pytest.raises(errors.SchemaFailure):
        store.meta("snapshot:s")


@pytest.mark.parametrize("damage", ["missing_key", "bad_date", "bad_label", "not_json", "json_list", "not_text",
                                    "deep_nesting", "naive_expiry", "naive_created", "short_hash"])
def test_a_malformed_meta_file_is_a_schema_failure(store, damage):
    path = meta_path(store)
    d = json.loads(path.read_text())
    if damage == "missing_key":
        d.pop("records")
        d["meta_hash"] = meta_hash({k: v for k, v in d.items() if k != "meta_hash"})
        path.write_text(json.dumps(d))
    elif damage == "bad_date":
        rewrite_meta(store, "snapshot:s", created_at="not a date")
    elif damage == "bad_label":
        rewrite_meta(store, "snapshot:s", label="SECRET")
    elif damage == "deep_nesting":
        path.write_text("[" * 200_000 + "]" * 200_000)
    elif damage == "naive_expiry":
        rewrite_meta(store, "snapshot:s", expires_at="2030-01-01T00:00:00")
    elif damage == "naive_created":
        rewrite_meta(store, "snapshot:s", created_at="2027-01-01T00:00:00")
    elif damage == "short_hash":
        rewrite_meta(store, "snapshot:s", hash="sha256:abc")
    elif damage == "not_json":
        path.write_text("{ nope")
    elif damage == "json_list":
        path.write_text("[1, 2]")
    else:
        path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(errors.SchemaFailure):
        store.meta("snapshot:s")


def test_a_forged_later_expiry_is_refused_because_the_pin_holds_the_expiry(store):
    from datetime import timedelta
    store.create("s", records(), masking_key=KEY, masking_key_id="k", expires_at=NOW + timedelta(days=1))
    reg = InMemoryRegistry()
    reg.put_snapshot_pin(pin_of(store, "snapshot:s"))
    rewrite_meta(store, "snapshot:s", expires_at="2099-01-01T00:00:00+00:00")
    with pytest.raises(errors.PolicyViolation, match="disagrees"):
        run(store, reg)


def test_the_pin_of_an_unknown_or_nul_id_is_refused_the_same_way_everywhere():
    reg = InMemoryRegistry()
    with pytest.raises(errors.NotFound):
        reg.get_snapshot_pin("snapshot:nope")
    with pytest.raises(errors.SchemaFailure):
        reg.get_snapshot_pin("snapshot:a\x00b")


def test_no_production_code_sets_the_test_only_unpinned_flag():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "services"
    hits = [str(p) for p in root.rglob("*.py") if "allow_unpinned_synthetic=True" in p.read_text()]
    assert hits == []
