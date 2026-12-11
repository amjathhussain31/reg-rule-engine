"""Type-directed random rule generator for differential fuzzing.

Produces rule dicts (some intentionally edgy: NULL-heavy negations, boundary
literals, aggregates over nullable fields). Output is passed through the real
validator, so generator bugs that produce invalid rules are simply rejected and
counted, not silently trusted.
"""
from __future__ import annotations

import random

STR_FIELDS = ["txn.type", "txn.channel", "txn.country", "txn.currency", "customer.segment", "customer.risk",
              "txn.mandate", "txn.auth", "txn.purpose"]
NUM_FIELDS = ["txn.amount", "account.age_days"]
NULLABLE = ["txn.amount", "txn.channel", "txn.country", "customer.risk", "account.age_days"]
STR_VOCAB = ["cash_deposit", "cash_withdrawal", "wire", "card", "upi", "branch", "atm", "online",
             "IN", "US", "AE", "INR", "USD", "retail", "sme", "corp", "low", "medium", "high", "none"]
NUM_LITS = ["0", "1", "5", "10", "99.99", "100", "9999.99", "10000", "10000.01", "500000", "999999.99",
            "1000000", "1000000.01", "2500.5", "30", "365", "1000"]
CMP_OPS = ["==", "!=", "<", "<=", ">", ">="]
GROUPS = ["customer_id", "account_id", "txn.channel", "txn.country", "txn.type", "customer.segment"]


class Fuzzer:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    # -- expressions -----------------------------------------------------
    def num(self, d: int, ops_left: list[int]) -> str:
        r = self.rng
        if d <= 0 or r.random() < 0.45:
            return r.choice(["txn.amount", "txn.amount", "account.age_days"]) if r.random() < 0.6 \
                else r.choice(NUM_LITS)
        kind = r.random()
        if kind < 0.15:
            return f"abs({self.num(d - 1, ops_left)})"
        if kind < 0.25:
            return f"(-{self.num(d - 1, ops_left)})"
        if kind < 0.35:
            return f"len({self.string(d - 1)})"
        if ops_left[0] <= 0:
            return r.choice(NUM_LITS)
        ops_left[0] -= 1
        op = r.choice(["+", "-", "*"])
        if op == "*":
            return f"({self.num(d - 1, ops_left)} * {r.choice(['2', '3', '0.5', '10', '100', '-1', '1.25'])})"
        return f"({self.num(d - 1, ops_left)} {op} {self.num(d - 1, ops_left)})"

    def string(self, d: int) -> str:
        r = self.rng
        if d <= 0 or r.random() < 0.6:
            return f"'{r.choice(STR_VOCAB)}'" if r.random() < 0.3 else r.choice(STR_FIELDS)
        fn = r.choice(["lower", "upper"])
        return f"{fn}({self.string(d - 1)})"

    def boolean(self, d: int) -> str:
        r = self.rng
        ops = [4]
        if d <= 0 or r.random() < 0.35:
            return self._atom(ops)
        kind = r.random()
        if kind < 0.2:
            return f"!({self.boolean(d - 1)})"
        if kind < 0.6:
            n = r.randint(2, 3)
            return "(" + f" {r.choice(['&&', '||'])} ".join(self.boolean(d - 1) for _ in range(n)) + ")"
        return self._atom(ops)

    def _atom(self, ops: list[int]) -> str:
        r = self.rng
        k = r.random()
        if k < 0.35:
            return f"{self.num(2, ops)} {r.choice(CMP_OPS)} {self.num(2, ops)}"
        if k < 0.55:
            return f"{self.string(1)} {r.choice(['==', '!='])} {self.string(1)}"
        if k < 0.70:
            items = ", ".join(f"'{r.choice(STR_VOCAB)}'" for _ in range(r.randint(1, 4)))
            return f"{r.choice(STR_FIELDS)} in [{items}]"
        if k < 0.80:
            items = ", ".join(r.choice(NUM_LITS) for _ in range(r.randint(1, 3)))
            return f"{r.choice(NUM_FIELDS)} in [{items}]"
        if k < 0.90:
            lo, hi = sorted(r.sample(NUM_LITS, 2), key=float)
            return f"{self.num(1, ops)} between {lo} and {hi}"
        if k < 0.97:
            return f"is_null({r.choice(NULLABLE)})"
        return r.choice(["true", "false"])

    # -- whole rules -----------------------------------------------------
    def rule(self, i: int) -> dict:
        r = self.rng
        scope: dict = {}
        if r.random() < 0.4:
            scope["segments"] = r.sample(["retail", "sme", "corp"], r.randint(1, 2))
        if r.random() < 0.3:
            scope["channels"] = r.sample(["branch", "atm", "online"], r.randint(1, 2))
        if r.random() < 0.3:
            scope["currency"] = r.choice(["INR", "USD"])
        rule = {
            "dsl_version": "1.0", "id": f"FUZZ-{i:05d}", "version": 1, "status": "draft",
            "scope": scope, "when": self.boolean(r.randint(1, 3)),
            "action": {"type": "raise_alert", "queue": "Q", "severity": r.choice(["low", "medium", "high"])},
            "effective": {"from": r.choice(["2026-12-01", "2026-12-25", "2027-01-01", "2027-01-05"])},
            "rationale": "fuzz",
            "provenance": {"circular": "C", "clause": "1", "obligation": "O", "span_hash": "sha256:00"},
        }
        if r.random() < 0.3:
            rule["effective"]["to"] = r.choice(["2027-01-03", "2027-01-10"])
        if rule["effective"]["from"] >= rule["effective"].get("to", "9999"):
            rule["effective"].pop("to", None)
        if r.random() < 0.65:
            fn = r.choice(["sum", "count", "min", "max", "count_distinct"])
            agg = {
                "fn": fn,
                "over": r.choice(["30m", "1h", "6h", "24h", "48h", "7d"]),
                "window": "sliding",
                "group_by": r.sample(GROUPS, r.randint(1, 2)),
            }
            if fn in ("sum", "min", "max"):
                agg["field"] = r.choice(NUM_FIELDS)
            elif fn == "count_distinct":
                agg["field"] = r.choice(NUM_FIELDS + STR_FIELDS)
            elif r.random() < 0.5:
                agg["field"] = r.choice(NULLABLE)
            if fn in ("count", "count_distinct"):
                agg["op"] = r.choice([">=", ">", "<=", "<", "==", "!="])
                agg["value"] = r.choice([0, 1, 2, 3, 5, 10])
            else:
                agg["op"] = r.choice([">=", ">", "<=", "<", "==", "!="])
                agg["value"] = r.choice(["0", "10000.00", "500000.00", "1000000.00", "250000.50"])
            rule["aggregate"] = agg
        return rule
