"""P1.1 commit 1: artefact IDs, hashes and the error taxonomy (Master Context 27.2 and 27.4)."""
from __future__ import annotations

import pytest

from services.contracts import errors, ids

UUID = "123e4567-e89b-42d3-a456-426614174000"

VALID = [
    "circular:CIR-2027-03",
    "clause:CIR-2027-03/4.2(b)",
    "obligation:OBL-0142",
    f"mapping:{UUID}",
    "rule:AML-CTR-001@3",
    f"impact:{UUID}",
    f"pack:{UUID}",
    "snapshot:snap-2027-01",
    f"approval:{UUID}",
    f"deployment:{UUID}",
]

INVALID = [
    "",
    "circular",  # no key
    "circular:",  # empty key
    "unknown:abc",  # unknown kind
    "circular: CIR-1",  # whitespace
    "clause:CIR-2027-03",  # clause needs circular/path
    "obligation:0142",  # must start OBL-
    "obligation:obl-0142",  # upper case only
    "mapping:not-a-uuid",
    "rule:AML-CTR-001",  # version missing
    "rule:AML-CTR-001@0",  # versions start at 1
    "rule:AML-CTR-001@x",
    "snapshot:../etc",
]


@pytest.mark.parametrize("text", VALID)
def test_valid_ids_round_trip(text):
    parsed = ids.parse_id(text)
    assert str(parsed) == text
    assert ids.make_id(parsed.kind, parsed.key) == text


@pytest.mark.parametrize("text", INVALID)
def test_invalid_ids_rejected(text):
    with pytest.raises(ids.IdError):
        ids.parse_id(text)


def test_expected_kind_is_enforced():
    assert ids.parse_id("obligation:OBL-1", kind="obligation").key == "OBL-1"
    with pytest.raises(ids.IdError):
        ids.parse_id("obligation:OBL-1", kind="clause")


def test_kinds_are_exactly_the_spec_list():
    assert set(ids.KINDS) == {
        "circular", "clause", "obligation", "mapping", "rule", "impact", "pack", "snapshot", "approval", "deployment",
    }


def test_rule_ref_helpers():
    assert ids.rule_artifact_id("AML-CTR-001", 3) == "rule:AML-CTR-001@3"
    assert ids.split_rule_key("AML-CTR-001@3") == ("AML-CTR-001", 3)
    with pytest.raises(ids.IdError):
        ids.rule_artifact_id("AML-CTR-001", 0)


def test_hash_helpers():
    h = ids.sha256_of("abc")
    assert h == "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert ids.sha256_of(b"abc") == h
    assert ids.is_hash(h)
    assert not ids.is_hash("sha256:" + "A" * 64)  # lower-case hex only
    assert not ids.is_hash("sha256:abc")
    assert not ids.is_hash("md5:" + "0" * 32)
    with pytest.raises(ids.IdError):
        ids.check_hash("sha256:abc")
    assert ids.check_hash(h) == h


# ---- error taxonomy (27.4) ----

# name -> (retry policy, raised-by is not tested here)
TABLE_27_4 = {
    "SchemaFailure": "no",
    "GroundingFailure": "no",
    "PolicyViolation": "no",
    "PolicyUnavailable": "later",
    "TransientProviderError": "backoff",
    "EvaluatorMismatch": "no",
    "Unbacktestable": "no",
    "EngineUnsupported": "no",
    "ApprovalInvalid": "no",
    "NotFound": "no",
    "Conflict": "no",
}


def test_taxonomy_matches_spec_table():
    assert set(errors.TAXONOMY) == set(TABLE_27_4)
    for name, retry in TABLE_27_4.items():
        assert errors.TAXONOMY[name].retry == retry, name


def test_only_transient_errors_are_retried_by_temporal():
    for name, cls in errors.TAXONOMY.items():
        assert cls("x").non_retryable is (name != "TransientProviderError"), name


def test_policy_unavailable_is_not_an_activity_retry_but_means_pause_and_retry_later():
    e = errors.PolicyUnavailable("opa down")
    assert e.retry == "later" and e.non_retryable


def test_application_error_mapping():
    from temporalio.exceptions import ApplicationError

    app = errors.NotFound("clause:X/1 missing").to_application_error()
    assert isinstance(app, ApplicationError)
    assert app.type == "NotFound" and app.non_retryable is True
    assert errors.TransientProviderError("429").to_application_error().non_retryable is False


def test_round_trip_from_type_name():
    assert errors.from_type("Conflict") is errors.Conflict
    with pytest.raises(KeyError):
        errors.from_type("Nope")


def test_all_errors_share_a_base_and_carry_no_payload_beyond_message():
    for cls in errors.TAXONOMY.values():
        assert issubclass(cls, errors.ContractError)
        assert str(cls("boom")) == "boom"
