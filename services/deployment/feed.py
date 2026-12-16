"""Synthetic traffic feed for the sandbox engine (item 6). Deployment zone only: it touches the engine.

Every cycle it generates a fresh batch of SYNTHETIC transactions (never real data), runs them through the engine and
records, for each rule currently in shadow / canary / live, how many transactions that stage SAW and how many alerts
(or shadow would-fires) the rule produced. The monitor (`services/rollout/monitor.py`, tolerance 25 % of the backtest's
fire rate) reads those observations; nothing here decides health.

Scenarios, chosen by a one-word file (`FEED_MODE_FILE`) so a person can change the world while a rollout runs:
  normal   the same distribution the backtest used
  spike    mandate drift: every transaction is a recurring-mandate payment of 20,000+ without strong
           authentication, so a rule about unauthenticated recurring payments fires far above its backtested rate.
           Drift is injected into the TRAFFIC, never into the observations: the monitor sees a real alert-rate
           breach computed by the real engine.
Anything else in the file is read as `normal`.
"""
from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from data.realistic import generate_realistic
from services.deployment.engine import SandboxAdapter, _pct, bucket

SCENARIOS = ("normal", "spike")


def read_mode(path: Path | None) -> str:
    try:
        word = path.read_text().strip() if path else "normal"
    except OSError:
        return "normal"
    return word if word in SCENARIOS else "normal"


def stage_of(mode: str, scope: str) -> str:
    return {"shadow": "shadow", "live": "live"}.get(mode) or f"canary-{_pct(scope)}"


def spike(records: list[dict]) -> list[dict]:
    # auth "none" (not NULL: `txn.auth != 'afa'` is false for NULL under the spec's NULL rules) and a retail purpose
    return [{**r, "txn.mandate": "recurring", "txn.auth": "none", "txn.purpose": "retail",
             "txn.amount": Decimal("20000") + (i % 7) * 1000} for i, r in enumerate(records)]


class TrafficFeed:
    def __init__(self, adapter: SandboxAdapter, record: Callable[[str, str, int, int], None], *,
                 mode: Callable[[], str] = lambda: "normal", batch: int = 500, customers: int = 2000,
                 seed0: int = 1000):
        self.adapter, self.record, self.mode = adapter, record, mode
        self.batch, self.customers, self._seeds = batch, customers, itertools.count(seed0)
        self.cycles = 0

    def step(self) -> list[tuple[str, str, int, int]]:
        """One cycle. Returns what it recorded: (rule hash, stage, alerts, records seen)."""
        recs = generate_realistic(self.batch, seed=next(self._seeds), customers=self.customers)
        if self.mode() == "spike":
            recs = spike(recs)
        out: list[tuple[str, str, int, int]] = []
        with self.adapter.lock:
            eng = self.adapter.engine
            tops = [h[-1] for h in eng.active.values() if h]
            a0, s0 = len(eng.alerts), len(eng.shadow_log)
            eng.run(recs)
            fired = eng.alerts[a0:] + eng.shadow_log[s0:]
            del eng.alerts[:], eng.shadow_log[:]          # the feed owns these logs: keep memory flat
            for p in tops:
                seen = len(recs) if p.mode != "canary" else sum(
                    1 for r in recs if bucket(r.get("customer_id")) < _pct(p.scope))
                out.append((p.rule_hash, stage_of(p.mode, p.scope), sum(1 for h, _ in fired if h == p.rule_hash), seen))
        for row in out:
            self.record(*row)
        self.cycles += 1
        return out

    def run(self, stop: threading.Event, interval: float = 2.0) -> None:
        while not stop.wait(interval):
            try:
                self.step()
            except Exception as e:  # noqa: BLE001 - a feed hiccup must not kill the worker; the monitor sees no traffic
                print(f"traffic feed cycle failed: {type(e).__name__}", flush=True)
