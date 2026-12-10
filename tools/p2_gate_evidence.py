"""P2 gate evidence: prints the hashes of the same backtest run repeatedly, and checks the result against an
independent brute-force oracle written here (not the project's evaluators). Usage: python tools/p2_gate_evidence.py"""
from __future__ import annotations

import sys
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.generator import generate  # noqa: E402
from services.contracts.fakes.registry import InMemoryRegistry  # noqa: E402
from services.contracts.models import SnapshotPin  # noqa: E402
from services.registry.labels import Label  # noqa: E402
from services.rules.backtest import Backtester, verify_result_hash  # noqa: E402
from services.rules.snapshot import ParquetSnapshotStore  # noqa: E402
from tests.helpers import make_rule  # noqa: E402

KEY = b"gate-evidence-masking-key-012345"
THRESHOLD = Decimal("1000000.00")


def build(root: Path, records):
    store = ParquetSnapshotStore(root)
    meta = store.create("gate", records, masking_key=KEY, masking_key_id="gate-key")
    return store, meta


def pins(store):
    """EVIDENCE ONLY, do not copy: a registry holding a pin read back from the store's own meta.json. A real pin must
    come from the metadata create() returned, never from a re-read of a file someone may have edited (P6 task)."""
    reg = InMemoryRegistry()
    m = store.meta("snapshot:gate")
    reg.put_snapshot_pin(SnapshotPin(snapshot_id="snapshot:gate", snapshot_hash=m["hash"],
                                     label=Label.parse(m["label"]), synthetic=m["synthetic"]))  # no expiry
    return reg


def oracle_window_fires(records) -> set[str]:
    """Rows that match `txn.type == 'cash_deposit'` and whose customer's cash deposits in [ts-24h, ts] sum >= 1,000,000.
    Plain nested loops over the raw (unmasked) records; the customer id is only a grouping key."""
    rows = [r for r in records if r["txn.type"] == "cash_deposit"]
    by_cust: dict[str, list[dict]] = {}
    for r in rows:
        by_cust.setdefault(r["customer_id"], []).append(r)
    fired = set()
    for group in by_cust.values():
        for r in group:
            lo = r["txn.ts"] - timedelta(hours=24)
            total = sum((o["txn.amount"] for o in group if lo <= o["txn.ts"] <= r["txn.ts"]
                         and o["txn.amount"] is not None), Decimal(0))
            if total >= THRESHOLD:
                fired.add(r["txn.id"])
    return fired


def main() -> int:
    records = generate(5000, seed=2027)
    agg_rule = make_rule(scope={}, effective={"from": "2026-01-01"})  # sum of cash deposits per customer over 24h
    flat_rule = make_rule(scope={}, effective={"from": "2026-01-01"}, aggregate=None,
                          when="txn.type == 'cash_deposit' && txn.amount >= 100000")
    old_rule = make_rule(scope={}, effective={"from": "2026-01-01"}, aggregate=None,
                         when="txn.type == 'cash_deposit' && txn.amount >= 500000")
    ok = True
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        store_a, meta_a = build(Path(a), records)
        store_b, meta_b = build(Path(b), records)  # rebuilt from scratch in a second place
        bt_a, bt_b = Backtester(store_a, registry=pins(store_a)), Backtester(store_b, registry=pins(store_b))

        print("== 1. the same backtest, run repeatedly ==")
        runs = [("store A, run 1", bt_a.run(agg_rule, "snapshot:gate")),
                ("store A, run 2", bt_a.run(agg_rule, "snapshot:gate")),
                ("store B (rebuilt), run 3", bt_b.run(agg_rule, "snapshot:gate"))]
        for name, r in runs:
            print(f"{name:26} snapshot_hash={r.snapshot_hash}\n{'':26} result_hash  ={r.result_hash}\n"
                  f"{'':26} engine={r.engine_version} fires={r.fires}/{r.records}")
        same = len({(r.snapshot_hash, r.result_hash, r.engine_version) for _, r in runs}) == 1
        print("identical hashes across all runs:", same, "| result hash verifies:", all(
            verify_result_hash(r) for _, r in runs))
        ok &= same

        print("\n== 2. ground truth (independent oracle) ==")
        truth = oracle_window_fires(records)
        got = runs[0][1].fires
        verdict = "MATCH" if got == len(truth) else "DIFFER"
        print(f"window rule: report fires={got}, oracle fires={len(truth)} -> {verdict}")
        ok &= got == len(truth) and len(truth) > 0
        flat_truth = sum(1 for r in records if r["txn.type"] == "cash_deposit" and r["txn.amount"] is not None
                         and r["txn.amount"] >= 100000)
        old_truth = sum(1 for r in records if r["txn.type"] == "cash_deposit" and r["txn.amount"] is not None
                        and r["txn.amount"] >= 500000)
        rep = bt_a.run(flat_rule, "snapshot:gate", current=old_rule)
        delta = rep.delta_vs_current.fires_delta
        print(f"flat rule:   report fires={rep.fires}, oracle={flat_truth}; current rule oracle={old_truth}; "
              f"report delta={delta}, oracle delta={flat_truth - old_truth}")
        ok &= delta == flat_truth - old_truth
        ok &= rep.fires == flat_truth and flat_truth > old_truth
        print("flags:", rep.guardrail_flags, "| label:", rep.label.name if hasattr(rep.label, "name") else rep.label)
    print("\nGATE EVIDENCE:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
