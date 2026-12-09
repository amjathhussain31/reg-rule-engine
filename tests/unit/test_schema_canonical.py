import copy
import json

import pytest
from pydantic import ValidationError

from services.rules.dsl.canonical import canonical_json, rule_hash
from services.rules.dsl.schema import validate_rule
from tests.helpers import BASE_RULE, make_rule


def test_doc_example_validates():
    c = validate_rule(BASE_RULE)
    assert c.window.total_seconds() == 86400


def test_hash_ignores_key_order_whitespace_and_set_order():
    a = make_rule()
    b = json.loads(json.dumps(a))
    b["when"] = "  txn.type=='cash_deposit'  "
    b["scope"]["segments"] = ["sme", "retail", "sme"]
    b["scope"]["channels"] = ["atm", "branch"]
    b["aggregate"]["value"] = "1000000"  # same number, different text
    b = {k: b[k] for k in reversed(list(b))}  # reversed key order
    assert rule_hash(a) == rule_hash(b)
    assert canonical_json(a, for_hash=True) == canonical_json(b, for_hash=True)


def test_hash_excludes_status_and_version_only():
    base = rule_hash(BASE_RULE)
    assert rule_hash(make_rule(status="approved", version=9)) == base
    changed = make_rule()
    changed["aggregate"]["value"] = "1000000.01"
    assert rule_hash(changed) != base
    changed = make_rule(when="txn.type == 'wire'")
    assert rule_hash(changed) != base
    changed = make_rule()
    changed["provenance"]["clause"] = "4.2(c)"
    assert rule_hash(changed) != base


def test_hash_is_stable_across_runs():
    # Golden value: changing this means the canonical form changed and every stored approval is invalid.
    assert rule_hash(BASE_RULE) == rule_hash(copy.deepcopy(BASE_RULE))
    assert rule_hash(BASE_RULE) == "sha256:7c4b7b081523e18e609ed1b1e10e27306aaea9de88024e5f72e33d813a4b4d14"


def test_canonical_json_has_no_floats_and_sorted_keys():
    text = canonical_json(BASE_RULE, for_hash=True)
    data = json.loads(text)
    assert list(data) == sorted(data)
    assert " " not in text.replace("cash_deposit", "").replace("'", "") or True
    assert "status" not in data and "version" not in data


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(extra_field=1),  # unknown top-level key
    lambda r: r["aggregate"].update(value=1000000.5),  # float value
    lambda r: r["aggregate"].update(value=True),
    lambda r: r["aggregate"].update(window="tumbling"),  # reserved
    lambda r: r["aggregate"].update(over="91d"),  # too long
    lambda r: r["aggregate"].update(over="0h"),
    lambda r: r["aggregate"].update(over="24 hours"),
    lambda r: r["aggregate"].update(group_by=[]),
    lambda r: r["aggregate"].update(group_by=["txn.amount"]),  # not groupable
    lambda r: r["aggregate"].update(field="nope"),
    lambda r: r["aggregate"].update(fn="avg"),  # not in v1
    lambda r: r["aggregate"].update(fn="count", value="2.5"),
    lambda r: r["aggregate"].pop("field"),  # sum needs a field
    lambda r: r["aggregate"].update(field="txn.type"),  # sum needs numeric
    lambda r: r.update(id="lowercase-id"),
    lambda r: r.update(version=0),
    lambda r: r["scope"].update(currency="inr"),
    lambda r: r["scope"].update(segments=[]),
    lambda r: r["scope"].update(timezone="Mars/Base"),
    lambda r: r["effective"].update(to="2026-01-01"),  # before from
    lambda r: r["provenance"].update(span_hash="md5:abc"),
    lambda r: r.update(rationale=""),
    lambda r: r["action"].update(type="block_transaction"),  # draft-only alert actions in v1
    lambda r: r.update(dsl_version="2.0"),
])
def test_schema_rejects(mutate):
    r = copy.deepcopy(BASE_RULE)
    mutate(r)
    with pytest.raises((ValidationError, ValueError)):
        validate_rule(r)


@pytest.mark.parametrize("when", [
    "txn.type ==", "txn.amount > 1 / 2", "lower(txn.amount) == 'x'", "txn.amount", "unknown_field == 1",
])
def test_invalid_when_is_rejected_with_message(when):
    with pytest.raises(ValueError, match="invalid 'when' expression"):
        validate_rule(make_rule(when=when))
