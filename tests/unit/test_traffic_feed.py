"""Item 6: the synthetic feed drives the REAL sandbox engine; the REAL monitor (25 % tolerance) judges the result."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from data.realistic import generate_realistic as generate
from services.contracts.models import ApprovalClaims
from services.deployment.engine import SandboxAdapter, bucket
from services.deployment.feed import TrafficFeed, read_mode, stage_of
from services.rollout.monitor import check
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.schema import validate_rule
from tests.unit.test_sandbox_engine import full

NOW = datetime(2026, 12, 12, tzinfo=UTC)


def claims_for(art):
    return ApprovalClaims(case_id="c", rule_id=art.rule_id, version=art.version, rule_hash=art.rule_hash,
                          approver="checker", role="approver", target_engines=["sandbox"], max_stage="shadow",
                          issued_at=NOW, expires_at=NOW + timedelta(hours=1), nonce="n")


def rig(mode="normal"):
    ad = SandboxAdapter(clock=lambda: NOW)
    art = ad.translate(full())
    receipt = ad.publish(art, claims_for(art))
    seen = defaultdict(lambda: [0, 0])
    state = {"mode": mode}

    def record(h, stage, alerts, records):
        seen[(h, stage)][0] += alerts
        seen[(h, stage)][1] += records
    return ad, receipt, seen, state, TrafficFeed(ad, record, mode=lambda: state["mode"])


def backtest_rate():
    """What the backtest would have said: the fire rate on the pinned 6,000-record synthetic snapshot (seed 3)."""
    recs = generate(6000, seed=3)
    fired = sum(1 for v in evaluate_rule(validate_rule(full()), recs).values() if v)
    return Decimal(fired) / Decimal(len(recs))


def verdict(seen, h, stage, expected):
    a, n = seen[(h, stage)]
    return check(alerts=a, records=n, expected_rate=expected, tolerance=Decimal("0.25"), adapter_ok=True)


def test_normal_traffic_stays_inside_the_25_percent_band_at_every_stage():
    expected = backtest_rate()
    for mode, scope, stage in (("shadow", "all", "shadow"), ("canary", "pct:10", "canary-10"),
                               ("canary", "pct:50", "canary-50"), ("live", "all", "live")):
        ad, receipt, seen, _, feed = rig()
        ad.activate(receipt, mode, scope)
        for _ in range(12):
            feed.step()
        v = verdict(seen, receipt.rule_hash, stage, expected)
        assert v["healthy"], (stage, v, expected)


def test_a_traffic_spike_is_a_real_breach_in_a_canary():
    expected = backtest_rate()
    ad, receipt, seen, state, feed = rig()
    ad.activate(receipt, "canary", "pct:10")
    for _ in range(4):
        feed.step()
    assert verdict(seen, receipt.rule_hash, "canary-10", expected)["healthy"]
    state["mode"] = "spike"
    for _ in range(4):
        feed.step()
    v = verdict(seen, receipt.rule_hash, "canary-10", expected)
    assert not v["healthy"] and v["breaches"] and "outside" in v["breaches"][0]
    assert Decimal(str(v["metrics"]["alert_rate"])) > expected * Decimal("1.25")   # the rate went UP, not down


def test_canary_stage_sees_only_its_bucket_and_shadow_raises_no_engine_alert():
    ad, receipt, seen, _, feed = rig()
    ad.activate(receipt, "canary", "pct:10")
    out = feed.step()
    recs = generate(feed.batch, seed=1000, customers=feed.customers)
    assert out == [(receipt.rule_hash, "canary-10", out[0][2], sum(1 for r in recs if bucket(r["customer_id"]) < 10))]
    ad2, r2, _, _, f2 = rig()
    ad2.activate(r2, "shadow")
    f2.step()
    assert ad2.engine.alerts == [] and ad2.engine.shadow_log == []      # the feed owns and clears the logs


def test_no_active_rule_records_nothing_and_a_rolled_back_rule_stops_being_observed():
    ad, receipt, seen, _, feed = rig()
    assert feed.step() == []
    ad.activate(receipt, "live")
    assert len(feed.step()) == 1
    ad.deactivate(receipt)
    assert feed.step() == []


def test_mode_file_reading_defaults_to_normal(tmp_path):
    f = tmp_path / "mode"
    assert read_mode(f) == "normal"
    f.write_text("spike\n")
    assert read_mode(f) == "spike"
    f.write_text("anything-else")
    assert read_mode(f) == "normal"
    assert stage_of("canary", "pct:1") == "canary-1" and stage_of("shadow", "all") == "shadow"
