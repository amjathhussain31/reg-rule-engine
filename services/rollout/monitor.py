"""Rollout monitor (P7.3, spec 8.4 step 4): alert rate against the expected band from the backtest, adapter health.
A breach is any of: alert rate outside expected * (1 +/- tolerance) once enough records were seen, adapter unhealthy."""
from __future__ import annotations

from decimal import Decimal


def check(*, alerts: int, records: int, expected_rate: Decimal, tolerance: Decimal, adapter_ok: bool,
          min_records: int = 200) -> dict:
    breaches = []
    if not adapter_ok:
        breaches.append("adapter unhealthy")
    rate = Decimal(alerts) / Decimal(records) if records else Decimal(0)
    if records >= min_records:
        lo, hi = expected_rate * (1 - tolerance), expected_rate * (1 + tolerance)
        if not lo <= rate <= hi:
            breaches.append(f"alert rate {rate:.4f} outside [{lo:.4f}, {hi:.4f}]")
    return {"healthy": not breaches, "breaches": breaches,
            "metrics": {"alert_rate": float(rate), "records": records}}
