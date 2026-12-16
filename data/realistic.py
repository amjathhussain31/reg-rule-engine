"""SYNTHETIC but plausible bank traffic for the demo snapshot and the traffic feed (no real data, nothing here is a
bank's actual distribution: every number below is an assumption to be replaced by the bank's own statistics).

`data.generator.generate` is a stress-test fuzzer for the differential tests: amounts uniform up to 20 lakh, AFA
status random. A rule judged on it fires on 40 % of rows, which says nothing about a real bank. This module keeps the
same record shape (timestamps, customers, segments come from `generate`) and redraws the fields the e-mandate rules
use: currency, amount, mandate, authentication, purpose.

Assumptions (all [A]):
- 94 % INR; amounts log-normal around INR 900 (about 1.5 % of ordinary payments are above INR 15,000);
- 15 % of payments run under a recurring e-mandate; of those, 12 % are large (INR 15,001 to 1,00,000: insurance
  premiums, mutual-fund subscriptions, credit-card bills) and the rest small subscriptions;
- 10 % of the small recurring debits are over INR 15,000 (they exist in real traffic: a rule has something to find);
- AFA was validated for 70 % of ordinary payments, 40 % of small recurring debits and 65 % of large recurring debits,
  so a rule "recurring, above INR 15,000, no AFA" fires on roughly 0.3 to 0.9 % of all records.
"""
from __future__ import annotations

import math
import random
from decimal import Decimal

from data.generator import generate

LARGE_PURPOSES = ["insurance", "mutual_fund", "card_bill"]


def _money(x: float) -> Decimal:
    return Decimal(f"{max(x, 1.0):.2f}")


def generate_realistic(n: int, seed: int = 0, customers: int | None = None) -> list[dict]:
    rng = random.Random(seed * 104729 + 5)
    out = []
    for r in generate(n, seed=seed, customers=customers):
        recurring = rng.random() < 0.15
        large = recurring and rng.random() < 0.12
        if rng.random() < 0.01:
            amount = None
        elif large:
            amount = _money(rng.uniform(15_001, 100_000))
        elif recurring:
            amount = _money(min(rng.lognormvariate(math.log(700), 0.9), 15_000))
            if rng.random() < 0.10:          # some debits above the limit (some of them without AFA: the violations)
                amount = _money(rng.uniform(15_001, 60_000))
        else:
            amount = _money(min(rng.lognormvariate(math.log(900), 1.3), 2_000_000))
        if recurring:
            afa = rng.random() < (0.65 if large else 0.40)
            auth = "afa" if afa else "none"
            purpose = rng.choice(LARGE_PURPOSES) if large else rng.choices(
                ["retail"] + LARGE_PURPOSES, weights=[55, 15, 12, 18])[0]
        else:
            auth = rng.choices(["afa", "none", None], weights=[70, 25, 5])[0]
            purpose = rng.choices(["retail", None], weights=[90, 10])[0]
        currency = rng.choices(["INR", "USD", "EUR"], weights=[94, 3.5, 2.5])[0]
        out.append({**r, "txn.amount": amount, "txn.currency": currency,
                    "txn.mandate": "recurring" if recurring else rng.choice([None, None, "none"]),
                    "txn.auth": auth, "txn.purpose": purpose})
    return out
