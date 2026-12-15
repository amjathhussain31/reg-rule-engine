"""Rollout monitor (P7.3, spec 8.4 step 4): alert rate against the expected band from the backtest, adapter health.
A breach is any of: alert rate outside the band once enough records were seen, adapter unhealthy.

The band is the spec's relative tolerance, expected * (1 +/- tolerance), WIDENED where the sample is too small to
tell: it is never narrower than `z` standard errors of a binomial rate at the expected rate (z = 4; the monitor looks
every few seconds, so many looks multiply the chance of a 3-sigma crossing). Found by the walkthrough: with ~220
records a canary's honest rate wanders by +/-1.5 points while a 25 % band around 5 % is only +/-1.3 wide, and honest
traffic halted rollouts about 4 times in 10. With many records the plain 25 % tolerance rules. A real drift (5 % to
39 %) is far outside either, and a silent rule (no alerts where 10 or more are expected) is always a breach.
Decision [A] recorded in docs/PROGRESS.md (owner may change z)."""
from __future__ import annotations

from decimal import Decimal

Z = Decimal(4)


def band(expected_rate: Decimal, tolerance: Decimal, records: int, z: Decimal = Z) -> tuple[Decimal, Decimal]:
    lo, hi = expected_rate * (1 - tolerance), expected_rate * (1 + tolerance)
    if records > 0:
        se = (expected_rate * (1 - expected_rate) / Decimal(records)).sqrt()
        lo, hi = min(lo, expected_rate - z * se), max(hi, expected_rate + z * se)
    return max(lo, Decimal(0)), hi


def check(*, alerts: int, records: int, expected_rate: Decimal, tolerance: Decimal, adapter_ok: bool,
          min_records: int = 200, z: Decimal = Z) -> dict:
    breaches = []
    if not adapter_ok:
        breaches.append("adapter unhealthy")
    rate = Decimal(alerts) / Decimal(records) if records else Decimal(0)
    if records >= min_records:
        lo, hi = band(expected_rate, tolerance, records, z)
        silent = alerts == 0 and expected_rate * records >= 10      # a wide small-sample band must not hide silence
        if silent or not lo <= rate <= hi:
            breaches.append(f"alert rate {rate:.4f} outside [{lo:.4f}, {hi:.4f}]")
    return {"healthy": not breaches, "breaches": breaches,
            "metrics": {"alert_rate": float(rate), "records": records}}
