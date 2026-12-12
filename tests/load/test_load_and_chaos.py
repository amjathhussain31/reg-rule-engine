"""P9.4: load and chaos checks that run without Docker.

Load: a 100,000-record backtest finishes in bounded time and twice gives the identical result hash.
Chaos: EVERY combination of provider failures x data class x gateway mode (exhaustive, so no seed to lose) either
answers from an allowed model or fails with a typed error; internal data never reaches the cloud model, restricted
data never reaches any model, and no prompt text lands in the audit sink.
"""
import itertools
import time
from datetime import UTC, datetime

import pytest

from data.generator import generate
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from tests.helpers import make_rule
from tests.integration.test_gateway import Env

NOW = datetime(2027, 1, 20, tzinfo=UTC)


def test_backtest_of_100k_records_is_bounded_and_reproducible(tmp_path):
    from services.contracts.fakes.registry import InMemoryRegistry
    reg = InMemoryRegistry()
    store = ParquetSnapshotStore(tmp_path / "s")
    create_and_pin(store, reg, "snapshot:load", generate(100_000, seed=5), actor="registrar", synthetic=True,
                   masking="none")
    rule = make_rule(when="txn.type == 'cash_deposit' && txn.amount >= 10000", scope=None, aggregate=None,
                     effective={"from": "2020-01-01"})
    bt = Backtester(store, registry=reg)
    t0 = time.monotonic()
    a = bt.run(rule, "snapshot:load")
    took = time.monotonic() - t0
    b = bt.run(rule, "snapshot:load")
    assert a.records == 100_000 and a.result_hash == b.result_hash
    assert took < 60, f"backtest of 100k records took {took:.1f}s"


@pytest.mark.parametrize("mode", ["hybrid", "local_only"])
def test_chaos_every_failure_combination_keeps_the_data_class_rules(mode):
    seen_ok = 0
    for fail_n in range(0, 4):
        for fail in itertools.combinations(("vllm", "ollama", "cloud"), fail_n):
            for art in ("pub", "int", "res"):
                e = Env(mode=mode, fail=fail)
                r = e.call(artifacts=art)
                assert r.status_code in (200, 403, 502, 503), (mode, fail, art, r.status_code, r.text[:200])
                if art == "res":
                    assert r.status_code == 403 and sum(e.calls(n) for n in ("vllm", "ollama", "cloud")) == 0
                if art == "int":
                    assert e.calls("cloud") == 0, (mode, fail)          # internal data never reaches the cloud model
                if mode == "local_only":
                    assert e.calls("cloud") == 0
                if r.status_code == 200:
                    seen_ok += 1
                    assert r.headers["X-Model-Used"]
                else:
                    assert "code" in r.json()["error"]                    # a typed error, never a bare 500
                for rec in e.audit.records:
                    assert "SECRET PROMPT TEXT" not in repr(rec)
    assert seen_ok > 0
