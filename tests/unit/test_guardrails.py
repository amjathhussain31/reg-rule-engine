"""P2.5: required fields, UNBACKTESTABLE detection and impact guardrail flags."""
from __future__ import annotations

from decimal import Decimal

import pytest

from services.contracts import errors
from services.contracts.models import SegmentStat
from services.rules.dsl.schema import validate_rule
from services.rules.guardrails import (
    EMPTY_SNAPSHOT,
    VOLUME_EXCEEDS_BASELINE,
    ZERO_FIRES,
    GuardrailConfig,
    assert_backtestable,
    evaluate_guardrails,
    missing_fields,
    required_fields,
    segment_flag,
)
from tests.helpers import make_rule


def test_required_fields_cover_scope_when_aggregate_and_the_always_needed_pair():
    c = validate_rule(make_rule())
    assert required_fields(c) == sorted({
        "txn.id", "txn.ts", "txn.type", "txn.amount", "customer_id",  # when + aggregate + group_by
        "customer.segment", "txn.channel", "txn.currency"})  # scope: segments, channels, currency


def test_required_fields_for_a_plain_rule():
    c = validate_rule(make_rule(aggregate=None, scope=None, when="txn.country == 'US' && txn.amount > 5"))
    assert required_fields(c) == ["txn.amount", "txn.country", "txn.id", "txn.ts"]


def test_required_fields_follow_every_expression_node():
    expr = "!(customer.risk in ['high', 'medium'] || account.age_days between 1 and 30) && lower(txn.channel) == 'atm'"
    c = validate_rule(make_rule(aggregate=None, scope=None, when=expr))
    assert required_fields(c) == ["account.age_days", "customer.risk", "txn.channel", "txn.id", "txn.ts"]


def test_missing_fields_and_assert_backtestable():
    req = ["txn.amount", "txn.id", "txn.ts", "customer.risk"]
    assert missing_fields(req, ["txn.amount", "txn.id", "txn.ts"]) == ["customer.risk"]
    assert missing_fields(req, req) == []
    assert_backtestable(req, req)
    with pytest.raises(errors.Unbacktestable, match="customer.risk"):
        assert_backtestable(req, ["txn.amount", "txn.id", "txn.ts"])
    assert errors.Unbacktestable.retry == "no"  # needs a human, never a blind retry


def seg(name, records, fires):
    rate = (Decimal(fires) / Decimal(records)).quantize(Decimal("0.000001")) if records else Decimal(0)
    return SegmentStat(segment=name, records=records, fires=fires, fire_rate=rate)


CFG = GuardrailConfig()  # volume 3x, skew 2x, at least 50 records in a segment


def test_volume_flag_boundary_is_strictly_more_than_the_multiple():
    kw = {"records": 1000, "segments": []}
    assert VOLUME_EXCEEDS_BASELINE not in evaluate_guardrails(fires=30, baseline_fires=10, **kw, config=CFG)
    assert VOLUME_EXCEEDS_BASELINE in evaluate_guardrails(fires=31, baseline_fires=10, **kw, config=CFG)
    assert VOLUME_EXCEEDS_BASELINE in evaluate_guardrails(fires=1, baseline_fires=0, **kw, config=CFG)
    assert VOLUME_EXCEEDS_BASELINE not in evaluate_guardrails(fires=0, baseline_fires=0, **kw, config=CFG)
    assert VOLUME_EXCEEDS_BASELINE not in evaluate_guardrails(fires=500, baseline_fires=None, **kw, config=CFG)
    wide = GuardrailConfig(volume_multiple=Decimal("10"))
    assert VOLUME_EXCEEDS_BASELINE not in evaluate_guardrails(fires=31, baseline_fires=10, **kw, config=wide)


def test_segment_skew_flags_a_segment_taking_a_disproportionate_share():
    segs = [seg("retail", 100, 40), seg("sme", 900, 10)]  # retail: 80% of fires, 10% of records
    flags = evaluate_guardrails(records=1000, fires=50, segments=segs, baseline_fires=None, config=CFG)
    assert flags == [segment_flag("retail")]
    assert segment_flag("retail") == "SEGMENT_DISPROPORTIONATE:retail"


def test_segment_skew_boundary_small_segments_and_no_fires():
    # exactly 2x the segment's share of records is not flagged; just above is
    even = [seg("a", 500, 40), seg("b", 500, 10)]  # a: 80% of fires vs 50% of records = 1.6x
    assert evaluate_guardrails(records=1000, fires=50, segments=even, baseline_fires=None, config=CFG) == []
    edge = [seg("a", 250, 20), seg("b", 750, 20)]  # a: 50% of fires vs 25% of records = exactly 2x
    assert evaluate_guardrails(records=1000, fires=40, segments=edge, baseline_fires=None, config=CFG) == []
    over = [seg("a", 250, 21), seg("b", 750, 19)]  # 52.5% vs 25% = 2.1x
    assert evaluate_guardrails(records=1000, fires=40, segments=over, baseline_fires=None, config=CFG) == [
        segment_flag("a")]
    tiny = [seg("a", 10, 10), seg("b", 990, 10)]  # a has 10 records: below the 50-record floor
    assert evaluate_guardrails(records=1000, fires=20, segments=tiny, baseline_fires=None, config=CFG) == []


def test_zero_fires_and_empty_snapshot_flags():
    assert evaluate_guardrails(records=100, fires=0, segments=[], baseline_fires=None, config=CFG) == [ZERO_FIRES]
    assert evaluate_guardrails(records=0, fires=0, segments=[], baseline_fires=None, config=CFG) == [EMPTY_SNAPSHOT]


def test_flags_are_sorted_and_deterministic():
    segs = [seg("sme", 100, 40), seg("retail", 100, 40), seg("corp", 800, 0)]
    a = evaluate_guardrails(records=1000, fires=80, segments=segs, baseline_fires=5, config=CFG)
    b = evaluate_guardrails(records=1000, fires=80, segments=list(reversed(segs)), baseline_fires=5, config=CFG)
    assert a == b == sorted(a) and len(a) == 3
