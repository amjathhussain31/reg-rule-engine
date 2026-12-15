"""ADR 0005 on real PostgreSQL: the vault, the single-use nonce set and the approver set are shared by every process."""
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.approval.pg_store import PostgresApprovalState, PostgresNonces, PostgresObservations, PostgresTokenVault
from services.approval.tokens import ApprovalService, TokenVerifier
from services.contracts import errors
from services.contracts.models import CaseInfo, Decision
from services.registry.postgres import PostgresRegistry
from tests.unit.test_approval_tokens import NOW, REF, H, P, approve


@pytest.fixture
def rig(db, pg_url, schema):
    reg = PostgresRegistry(pg_url, schema=schema)
    reg.put_case(CaseInfo(id="case-1", requested_by="maker", author="agent:rule-author"))
    key = Ed25519PrivateKey.generate()
    # two "processes": the approval side and the deployment side each open their OWN connections
    svc = ApprovalService(key, reg, PostgresTokenVault(pg_url, schema=schema), clock=lambda: NOW,
                          state=PostgresApprovalState(pg_url, schema=schema))
    deploy_vault = PostgresTokenVault(pg_url, schema=schema)
    v1 = TokenVerifier(key.public_key(), nonces=PostgresNonces(pg_url, schema=schema))
    v2 = TokenVerifier(key.public_key(), nonces=PostgresNonces(pg_url, schema=schema))
    yield svc, deploy_vault, v1, v2, PostgresObservations(pg_url, schema=schema), (pg_url, schema)
    reg.close()


def test_token_issued_by_one_process_is_redeemed_and_consumed_once_across_two_deploy_workers(rig):
    svc, vault, v1, v2, *_ = rig
    ref = svc.issue("case-1", REF, approve(), P("checker"))
    tok = vault.redeem(ref)
    assert v1.verify(tok, H, "sandbox", NOW + timedelta(minutes=1)).approver == "checker"
    with pytest.raises(errors.PolicyViolation, match="already used"):   # the OTHER worker sees the consumed nonce
        v2.verify(vault.redeem(ref), H, "sandbox", NOW + timedelta(minutes=2))


def test_unconsumed_checks_do_not_burn_the_token_but_see_a_consumed_one(rig):
    svc, vault, v1, v2, *_ = rig
    tok = vault.redeem(svc.issue("case-1", REF, approve(), P("checker")))
    v1.verify(tok, H, "sandbox", NOW, consume=False)
    v2.verify(tok, H, "sandbox", NOW, consume=False)
    v1.verify(tok, H, "sandbox", NOW)
    with pytest.raises(errors.PolicyViolation, match="already used"):
        v2.verify(tok, H, "sandbox", NOW, consume=False)


def test_unknown_or_malformed_reference_is_not_found(rig):
    _, vault, *_ = rig
    for bad in ("token:00000000-0000-0000-0000-000000000000", "nope", "x" * 500, ""):
        with pytest.raises(errors.NotFound):
            vault.redeem(bad)


def test_approvers_and_flags_are_shared_and_stage_tokens_count_distinct_approvers(rig):
    svc, vault, *_, (url, schema) = rig
    other = PostgresApprovalState(url, schema=schema)          # a governance worker's own connection
    with pytest.raises(errors.PolicyViolation, match="needs 2 distinct approvers, has 1"):
        svc.issue_stage("case-1", REF, approve("checker"), P("checker"), "canary", 2)
    assert other.approvers(H) == ["checker"]
    svc.issue_stage("case-1", REF, approve("checker-2"), P("checker-2"), "canary", 2)
    assert other.approvers(H) == ["checker", "checker-2"]
    svc.acknowledge("case-1", REF, P("checker"), ["volume_3x"])
    assert other.acknowledged(H) == ["volume_3x"] and svc.acknowledged_of(H) == ["volume_3x"]


def test_requester_still_gets_no_token_with_postgres_state(rig):
    svc, *_ = rig
    with pytest.raises(errors.PolicyViolation, match="maker-checker"):
        svc.issue("case-1", REF, Decision(approver="maker", decision="approve", rule_hash=H), P("maker"))


def test_observations_add_up_per_rule_hash_and_stage(rig):
    *_, obs, _ = rig
    obs.record(H, "canary-1", 3, 100)
    obs.record(H, "canary-1", 2, 50)
    obs.record(H, "shadow", 9, 9)
    assert obs.totals(H, "canary-1") == (5, 150)
    assert obs.totals(H, "live") == (0, 0)


def test_the_state_tables_cannot_be_changed_or_deleted(rig, db):
    svc, vault, *_ , (url, schema) = rig
    svc.issue("case-1", REF, approve(), P("checker"))
    import psycopg
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(f"SET search_path={schema},public")
        for table in ("approval_token", "approver_record"):
            with pytest.raises(psycopg.errors.RaiseException):
                c.execute(f"DELETE FROM {table}")
            with pytest.raises(psycopg.errors.RaiseException):
                c.execute(f"TRUNCATE {table}")


def test_grants_survive_a_restart_and_the_newest_row_per_kind_wins(db, pg_url, schema):
    from services.api.grants import PostgresGrants
    a = PostgresGrants(pg_url, schema=schema)
    a.remember("case-1", publish={"approval_id": "approval:1", "ref": "token:aaa", "rule_hash": H})
    a.remember("case-1", canary="token:bbb")
    a.remember("case-1", canary="token:ccc")
    a.close()
    b = PostgresGrants(pg_url, schema=schema)                      # a new API process
    try:
        assert b.get("case-1") == {"publish": {"approval_id": "approval:1", "ref": "token:aaa", "rule_hash": H},
                                   "canary": "token:ccc"}
        assert b.get("case-2") == {}
        with pytest.raises(ValueError):
            b.remember("case-1", admin="token:x")
    finally:
        b.close()
