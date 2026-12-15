from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.approval.tokens import ApprovalService, TokenVault, TokenVerifier
from services.contracts import errors
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import CaseInfo, Decision, RuleRef

H = "sha256:" + "a" * 64
REF = RuleRef(rule_id="R-1", version=1, rule_hash=H)
NOW = datetime(2026, 12, 12, 10, tzinfo=UTC)


@dataclass(frozen=True)
class P:
    subject: str
    roles: frozenset = frozenset({"approver"})


def rig():
    reg = InMemoryRegistry()
    reg.put_case(CaseInfo(id="case-1", requested_by="maker", author="agent:rule-author"))
    key, vault = Ed25519PrivateKey.generate(), TokenVault()
    return ApprovalService(key, reg, vault, clock=lambda: NOW), vault, TokenVerifier(key.public_key())


def approve(who="checker", h=H):
    return Decision(approver=who, decision="approve", rule_hash=h)


def test_issue_returns_a_reference_and_the_token_verifies_once():
    svc, vault, ver = rig()
    ref = svc.issue("case-1", REF, approve(), P("checker"))
    assert ref.startswith("token:") and "." not in ref                      # the signed token is not handed out
    tok = vault.redeem(ref)
    assert "checker" not in repr(tok) or "**********" in repr(tok)          # SecretStr: never in a repr
    claims = ver.verify(tok, H, "sandbox", NOW + timedelta(minutes=5))
    assert claims.rule_hash == H and claims.approver == "checker"
    with pytest.raises(errors.PolicyViolation, match="already used"):
        ver.verify(tok, H, "sandbox", NOW + timedelta(minutes=6))


@pytest.mark.parametrize("who", ["maker", "MAKER", "agent:rule-author", "ｍａｋｅｒ"])
def test_requester_or_author_never_get_a_token(who):
    svc, *_ = rig()
    with pytest.raises(errors.PolicyViolation):
        svc.issue("case-1", REF, approve(who), P(who))


def test_reject_wrong_role_and_wrong_hash_get_no_token():
    svc, *_ = rig()
    with pytest.raises(errors.PolicyViolation):
        svc.issue("case-1", REF, Decision(approver="checker", decision="reject", rule_hash=H), P("checker"))
    with pytest.raises(errors.PolicyViolation):
        svc.issue("case-1", REF, approve(), P("checker", frozenset({"analyst"})))
    with pytest.raises(errors.Conflict):
        svc.issue("case-1", REF, approve(h="sha256:" + "b" * 64), P("checker"))


def test_verifier_refuses_other_hash_engine_expired_tampered_and_foreign_keys():
    svc, vault, ver = rig()
    tok = vault.redeem(svc.issue("case-1", REF, approve(), P("checker")))
    later = NOW + timedelta(minutes=1)
    with pytest.raises(errors.PolicyViolation, match="different rule hash"):
        ver.verify(tok, "sha256:" + "c" * 64, "sandbox", later)
    with pytest.raises(errors.PolicyViolation, match="engine"):
        ver.verify(tok, H, "drools-prod", later)
    with pytest.raises(errors.PolicyViolation, match="expired"):
        ver.verify(tok, H, "sandbox", NOW + timedelta(days=2))
    body, sig = tok.token.get_secret_value().split(".")
    forged = tok.model_copy(update={"token": tok.token.__class__(body[:-2] + "AA." + sig)})
    with pytest.raises(errors.PolicyViolation, match="signed"):
        ver.verify(forged, H, "sandbox", later)
    other = TokenVerifier(Ed25519PrivateKey.generate().public_key())
    with pytest.raises(errors.PolicyViolation, match="signed"):
        other.verify(tok, H, "sandbox", later)


def test_clock_skew_on_the_not_before_bound_is_tolerated_but_expiry_stays_strict():
    """Found by the first laptop run: a WSL2 wall clock stepping back up to 6 s made a fresh token look 'not yet
    valid' (a 1-in-4 flake of the demo). Separate zones on separate hosts need the same tolerance."""
    svc, vault, ver = rig()
    tok = vault.redeem(svc.issue("case-1", REF, approve(), P("checker")))
    ver.verify(tok, H, "sandbox", NOW - timedelta(seconds=6), consume=False)           # skewed back 6 s: accepted
    with pytest.raises(errors.PolicyViolation, match="not yet valid"):
        ver.verify(tok, H, "sandbox", NOW - timedelta(seconds=60), consume=False)       # a minute early: refused
    with pytest.raises(errors.PolicyViolation, match="expired"):
        ver.verify(tok, H, "sandbox", NOW + timedelta(hours=24), consume=False)         # expiry has no leeway
    strict = TokenVerifier(ver._pub, leeway=timedelta(0))
    with pytest.raises(errors.PolicyViolation, match="not yet valid"):
        strict.verify(tok, H, "sandbox", NOW - timedelta(seconds=1), consume=False)
