"""Seeded synthetic transactions for backtests and differential tests.

Includes deliberate edge cases: exact 24h/7d gaps, one-second-off gaps, equal
timestamps, NULLs in nullable fields, amounts sitting on round thresholds, and
rows straddling the effective date. All strings are ASCII.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from decimal import Decimal

TYPES = ["cash_deposit", "cash_withdrawal", "wire", "card", "upi"]
CHANNELS = ["branch", "atm", "online", None]
COUNTRIES = ["IN", "US", "AE", None]
SEGMENTS = ["retail", "sme", "corp"]
RISKS = ["low", "medium", "high", None]
CURRENCIES = ["INR", "INR", "INR", "USD"]
EDGE_AMOUNTS = ["0.00", "0.01", "9999.99", "10000.00", "10000.01", "500000.00",
                "999999.99", "1000000.00", "1000000.01"]
EFFECTIVE_EDGES = [datetime(2026, 12, 25), datetime(2027, 1, 1), datetime(2027, 1, 3),
                   datetime(2027, 1, 5), datetime(2027, 1, 10)]
DEFAULT_START = datetime(2026, 12, 20)  # straddles the 2027-01-01 effective date


def _mandate_fields(r: random.Random) -> dict:
    recurring = r.random() < 0.3
    return {
        "txn.mandate": "recurring" if recurring else r.choice([None, None, "none"]),
        "txn.auth": r.choice(["afa", "none", None]) if r.random() < 0.95 else None,
        "txn.purpose": r.choice(["retail", "retail", "insurance", "mutual_fund", "card_bill", None]),
    }


def generate(n: int, seed: int = 0, customers: int | None = None, start: datetime = DEFAULT_START,
             span_days: int = 24) -> list[dict]:
    rng = random.Random(seed)
    # separate stream for the recurring-payment fields (added in P5.5), so older seeds keep every other value
    rng_m = random.Random(seed * 7919 + 17)
    n_cust = customers or max(5, n // 40)
    profiles = []
    for c in range(n_cust):
        profiles.append({
            "customer_id": f"C{c:05d}",
            "account_id": f"A{c:05d}{rng.randint(0, 1)}",
            "segment": rng.choice(SEGMENTS),
            "risk": rng.choice(RISKS),
            "age": rng.choice([None, rng.randint(0, 4000)]),
        })
    records: list[dict] = []
    last_ts: dict[str, datetime] = {}
    for i in range(n):
        p = rng.choice(profiles)
        prev = last_ts.get(p["customer_id"])
        roll = rng.random()
        if prev is not None and roll < 0.05:
            ts = prev  # identical timestamp
        elif prev is not None and roll < 0.10:
            ts = prev + timedelta(hours=24)  # exactly one day later
        elif prev is not None and roll < 0.13:
            ts = prev + timedelta(hours=24, seconds=1)
        elif prev is not None and roll < 0.16:
            ts = prev + timedelta(hours=24, seconds=-1)
        elif prev is not None and roll < 0.18:
            ts = prev + timedelta(days=7)
        elif roll < 0.20:  # rows sitting exactly on, or one second either side of, effective dates
            ts = rng.choice(EFFECTIVE_EDGES) + timedelta(seconds=rng.choice([-1, 0, 0, 1]))
        else:
            ts = start + timedelta(seconds=rng.randint(0, span_days * 86400))
        last_ts[p["customer_id"]] = ts
        if rng.random() < 0.02:
            amount = None
        elif rng.random() < 0.3:
            amount = Decimal(rng.choice(EDGE_AMOUNTS))
        else:
            amount = Decimal(rng.randint(0, 2_000_000_00)) / 100
        records.append({
            "txn.id": f"t{i:07d}",
            "txn.ts": ts,
            "txn.type": rng.choice(TYPES),
            "txn.amount": amount,
            "txn.currency": rng.choice(CURRENCIES),
            "txn.channel": rng.choice(CHANNELS),
            "txn.country": rng.choice(COUNTRIES),
            "customer_id": p["customer_id"],
            "account_id": p["account_id"],
            "customer.segment": p["segment"],
            "customer.risk": p["risk"],
            "account.age_days": p["age"],
            **_mandate_fields(rng_m),
        })
    return records
