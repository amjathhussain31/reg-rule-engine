"""P7.3: rollout controller on the real sandbox adapter: stages, gates, monitors, auto-halt + verified rollback,
human resume/abandon (P7 gate: a breach halts and rolls back automatically)."""
import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from services.contracts.models import ApprovalClaims
from services.deployment.engine import SandboxAdapter, bucket
from services.rollout import monitor
from services.rollout.core import DEFAULT_PLAN, RolloutOps, RolloutStatus, Signals, run_rollout
from tests.helpers import rec
from tests.unit.test_sandbox_engine import full

NOW = datetime(2026, 12, 12, tzinfo=UTC)


def claims(a):
    return ApprovalClaims(case_id="c", rule_id=a.rule_id, version=a.version, rule_hash=a.rule_hash, approver="x",
                          role="approver", target_engines=["sandbox"], max_stage="live", issued_at=NOW,
                          expires_at=NOW + timedelta(hours=1), nonce="n")


class Rig:
    def __init__(self, breach_at=None, gate_deny=None):
        self.ad = SandboxAdapter(clock=lambda: NOW)
        v1, v2 = self.ad.translate(full()), self.ad.translate(full(version=2, when="txn.amount > 5"))
        self.r1, self.r2 = self.ad.publish(v1, claims(v1)), self.ad.publish(v2, claims(v2))
        self.ad.activate(self.r1, "live")                      # v1 is live before the rollout of v2
        self.v1, self.v2 = v1.rule_hash, v2.rule_hash
        self.events, self.slept, self.checks = [], timedelta(0), 0
        self.breach_at, self.gate_deny, self.sig = breach_at, gate_deny, Signals()

    async def activate(self, mode, percent):
        self.ad.activate(self.r2, mode, "all" if mode != "canary" else f"pct:{percent}")

    async def deactivate(self):
        self.ad.deactivate(self.r2)
        return self.ad.current("R-1") == (self.v1, "live")    # verified: pointer back on the previous version

    async def monitor(self, stage):
        self.checks += 1
        if self.breach_at == stage:
            return {"healthy": False, "breaches": ["alert rate 3x expected"]}
        return {"healthy": True}

    async def gate(self, stage):
        return {"allow": stage != self.gate_deny, "reasons": ["needs 2 approvers"]}

    async def audit(self, action, detail):
        self.events.append(action)

    async def sleep(self, d):
        self.slept += d

    async def wait_for(self, pred):
        while not pred():
            await asyncio.sleep(0)

    def ops(self):
        return RolloutOps(self.activate, self.deactivate, self.monitor, self.gate, self.audit, self.sleep,
                          self.wait_for)


def test_happy_rollout_goes_shadow_canaries_live_with_dwell_and_checks():
    r = Rig()
    st = asyncio.run(run_rollout(DEFAULT_PLAN, r.ops(), r.sig, RolloutStatus()))
    assert st.state == "completed" and st.history == ["shadow", "canary-1", "canary-10", "canary-50", "live"]
    assert r.ad.current("R-1") == (r.v2, "live")
    assert r.slept >= timedelta(hours=24 + 6 + 12 + 24 + 1) and r.checks > 50


def test_breach_halts_and_rolls_back_automatically_then_waits_for_a_human():
    r = Rig(breach_at="canary-10")

    async def scenario():
        task = asyncio.ensure_future(run_rollout(DEFAULT_PLAN, r.ops(), r.sig, st := RolloutStatus()))
        for _ in range(200):
            await asyncio.sleep(0)
        assert not task.done()                                 # waiting for a human, never auto-resumes
        assert st.state == "rolled_back" and r.ad.current("R-1") == (r.v1, "live")
        assert "deploy.halted" in r.events and "deploy.rolled_back" in r.events
        r.sig.abandon = True
        return await task

    st = asyncio.run(scenario())
    assert st.state == "abandoned" and r.ad.current("R-1") == (r.v1, "live")
    assert r.v2 in r.ad.engine.artifacts                       # rollback deletes nothing (pointer flip)


def test_resume_retries_from_shadow_after_the_cause_is_fixed():
    r = Rig(breach_at="canary-1")

    async def scenario():
        task = asyncio.ensure_future(run_rollout(DEFAULT_PLAN, r.ops(), r.sig, RolloutStatus()))
        for _ in range(200):
            await asyncio.sleep(0)
        r.breach_at = None
        r.sig.resume = True
        return await task

    st = asyncio.run(scenario())
    assert st.state == "completed" and "resumed" in st.history and st.history.count("shadow") == 2


def test_gate_denial_halts_before_the_stage_and_human_halt_signal_works():
    r = Rig(gate_deny="canary-50")

    async def scenario(rig, pre=None):
        task = asyncio.ensure_future(run_rollout(DEFAULT_PLAN, rig.ops(), rig.sig, st := RolloutStatus()))
        for _ in range(200):
            await asyncio.sleep(0)
        rig.sig.abandon = True
        await task
        return st

    st = asyncio.run(scenario(r))
    assert "canary-50" not in st.history and any("gate denied" in b for b in st.breaches)
    assert r.ad.current("R-1") == (r.v1, "live")
    h = Rig()
    h.sig.halt = True
    st2 = asyncio.run(scenario(h))
    assert st2.breaches == ["human halt"] and h.ad.current("R-1") == (h.v1, "live")


def test_canary_splits_customers_by_stable_bucket_and_shadow_never_alerts():
    r = Rig()
    r.ad.activate(r.r2, "canary", "pct:50")
    recs = [rec(i, "2026-05-01T10:00:00", "20000.00", cust=f"C{i}", txn__mandate="recurring", txn__auth="none",
                txn__purpose="retail") for i in range(200)]
    r.ad.engine.run(recs)
    by_v2 = {t for h, t in r.ad.engine.alerts if h == r.v2}
    by_v1 = {t for h, t in r.ad.engine.alerts if h == r.v1}
    canary = {f"t{i:03d}" for i in range(200) if bucket(f"C{i}") < 50}
    assert by_v2 == canary and by_v1 == {f"t{i:03d}" for i in range(200)} - canary
    assert 60 < len(canary) < 140


def test_monitor_band():
    ok = monitor.check(alerts=100, records=1000, expected_rate=Decimal("0.1"), tolerance=Decimal("0.25"),
                       adapter_ok=True)
    bad = monitor.check(alerts=300, records=1000, expected_rate=Decimal("0.1"), tolerance=Decimal("0.25"),
                        adapter_ok=True)
    few = monitor.check(alerts=50, records=100, expected_rate=Decimal("0.1"), tolerance=Decimal("0.25"),
                        adapter_ok=True)
    assert ok["healthy"] and not bad["healthy"] and few["healthy"]
    assert not monitor.check(alerts=0, records=0, expected_rate=Decimal("0.1"), tolerance=Decimal("0.25"),
                             adapter_ok=False)["healthy"]


def test_deploy_activities_need_a_signed_token_for_the_stage_and_deactivate_is_verified():
    import pytest
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from temporalio.exceptions import ApplicationError
    from temporalio.testing import ActivityEnvironment

    from services.api.auth import Principal
    from services.approval.tokens import ApprovalService, TokenVault, TokenVerifier
    from services.contracts.fakes.audit import InMemoryAuditLog
    from services.contracts.fakes.registry import InMemoryRegistry
    from services.contracts.models import CaseInfo, Decision, RuleRef
    from services.deployment import worker
    from services.deployment.service import DeploymentService
    r = Rig()
    reg, audit, vault, key = InMemoryRegistry(), InMemoryAuditLog(), TokenVault(), Ed25519PrivateKey.generate()
    reg.put_case(CaseInfo(id="c", requested_by="maker", author="agent"))
    svc = ApprovalService(key, reg, vault, max_stage="shadow")
    ref = RuleRef(rule_id="R-1", version=2, rule_hash=r.v2)
    dec = lambda who: Decision(approver=who, decision="approve", rule_hash=r.v2)  # noqa: E731
    p1, p2 = (Principal(w, frozenset({"approver"})) for w in ("checker1", "checker2"))
    shadow_tok = svc.issue("c", ref, dec("checker1"), p1)
    with pytest.raises(Exception, match="needs 2 distinct approvers"):          # one approver is not enough for canary
        svc.issue_stage("c", ref, dec("checker1"), p1, "canary", 2)
    canary_tok = svc.issue_stage("c", ref, dec("checker2"), p2, "canary", 2)
    worker.configure(DeploymentService(reg, audit, vault, TokenVerifier(key.public_key()), {"sandbox": r.ad}))
    rec_ = r.r2.model_dump(mode="json")
    try:
        env = ActivityEnvironment()
        for bad_mode, tok in (("canary", ""), ("canary", shadow_tok), ("live", canary_tok), ("canary", "token:nope")):
            with pytest.raises(ApplicationError):
                env.run(worker.activate_rule, rec_, bad_mode, 10, tok)
        assert r.ad.current("R-1") == (r.v1, "live")                            # nothing changed
        assert "auth.denied" in [e.action for e in audit.events]
        env.run(worker.activate_rule, rec_, "canary", 10, canary_tok)
        assert r.ad.current("R-1") == (r.v2, "canary")
        env.run(worker.activate_rule, rec_, "canary", 50, canary_tok)           # same approval, next canary step
        with pytest.raises(ApplicationError):
            env.run(worker.deactivate_rule, rec_, "")                       # no token, no rollback
        assert env.run(worker.deactivate_rule, rec_, shadow_tok) is True
        assert r.ad.current("R-1") == (r.v1, "live")
    finally:
        worker.configure(None)


def test_rollout_workflow_module_imports_and_declares_the_signals():
    from services.rollout.workflow import RolloutWorkflow
    for name in ("halt", "rollback", "resume", "abandon", "status", "run"):
        assert hasattr(RolloutWorkflow, name)


def test_rollback_removes_every_pointer_of_a_buried_version():
    """P9.2 review S1: v1 live, v2 canary, v3 shadow on top; rolling back v2 must not bring it back later."""
    r = Rig()
    v3 = r.ad.translate(full(version=3, when="txn.amount > 7"))
    r3 = r.ad.publish(v3, claims(v3))
    r.ad.activate(r.r2, "canary", "pct:50")
    r.ad.activate(r3, "shadow", "all")
    r.ad.deactivate(r.r2)
    assert not r.ad.holds(r.r2)
    r.ad.deactivate(r3)
    assert r.ad.current("R-1") == (r.v1, "live")


def _check(alerts, records, expected="0.0526", z=None):
    kw = {} if z is None else {"z": z}
    return monitor.check(alerts=alerts, records=records, expected_rate=Decimal(expected), tolerance=Decimal("0.25"),
                         adapter_ok=True, **kw)


def test_monitor_does_not_halt_on_sampling_noise_in_a_small_canary():
    """The false halt found by the first walkthrough: 20 alerts in 222 records (0.0901) against 0.0526 is 2.5 standard
    errors out: inside the widened band, but outside the plain 25 % band (0.0395-0.0658)."""
    assert _check(20, 222)["healthy"]
    assert not _check(20, 222, z=Decimal(0))["healthy"]          # without the allowance, the old behaviour


def test_monitor_still_halts_on_real_drift_at_any_sample_size():
    for n in (200, 222, 600, 5000):
        v = _check(int(n * 0.39), n)                              # the spike: 39 % against 5.3 %
        assert not v["healthy"] and "outside" in v["breaches"][0], n
        assert not _check(0, n)["healthy"] or n < 200            # a rule that went silent is a breach too


def test_with_many_records_the_plain_25_percent_band_rules():
    lo, hi = monitor.band(Decimal("0.0526"), Decimal("0.25"), 1_000_000)
    assert (lo, hi) == (Decimal("0.03945"), Decimal("0.065750"))     # exactly 0.0526 * 0.75 and * 1.25
    assert not _check(7000, 100_000)["healthy"]                   # 7 % at n = 100,000: a 33 % rise is caught
    lo2, hi2 = monitor.band(Decimal("0.0526"), Decimal("0.25"), 222)
    assert lo2 < lo and hi2 > hi                                  # a small sample widens the band, never narrows it


def test_monitor_tolerates_the_feeds_real_rate_over_a_large_canary():
    """Second false halt of the walkthrough: canary-50 saw 188 alerts in 2,788 records (0.0674) against an expected
    0.0526; the feed's honest rate is about 0.057 and the band was 0.0658 wide at z = 3."""
    assert _check(188, 2788)["healthy"]
