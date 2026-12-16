"""One-shot: create and pin the synthetic backtest snapshot (a trusted registrar step, never an agent's).
Idempotent: if the snapshot is already pinned the command does nothing.

    DATABASE_URL=... SNAPSHOT_ROOT=... python tools/seed_snapshot.py [snapshot_id]
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from data.realistic import generate_realistic  # synthetic, plausible transactions (no real data)
from services.registry.audit_pg import PostgresAuditLog
from services.registry.postgres import PostgresRegistry
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin


def main() -> None:
    sid = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SNAPSHOT_ID", "snapshot:demo-v2")
    url, root = os.environ["DATABASE_URL"], Path(os.environ["SNAPSHOT_ROOT"])
    reg, store = PostgresRegistry(url), ParquetSnapshotStore(root)
    if sid in store.list():
        print(f"{sid} already exists")
        return
    create_and_pin(store, reg, sid, generate_realistic(6000, seed=3), actor="registrar",
                   audit=PostgresAuditLog(url), synthetic=True, masking="none")
    print(f"{sid} created and pinned")


if __name__ == "__main__":
    main()
