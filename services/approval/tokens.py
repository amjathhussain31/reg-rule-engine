"""Approval tokens (P6.4, invariant 4): Ed25519-signed, bound to the rule hash, single use, short-lived.

Decided here (FAST BUILD, within D1-D10/ADR 0001-0003; owner design points of P1.1):
- The signing key lives only in the governance component (`ApprovalService`), never in an agent worker (27.5 put
  `issue_approval_token` on agents-light; that queue is NOT used for it).
- The token never travels through Temporal history or API responses: callers get an `approval_ref`
  (`token:<uuid>`), and only the deployment zone resolves it (`TokenVault.redeem`) and verifies it.
- A token is issued only for an `approve` decision by a subject with the approver role who is neither the case's
  requester nor the rule's author, for the exact rule hash the approver reviewed.
Token format: base64url(canonical claims JSON) "." base64url(Ed25519 signature over those bytes).
"""
from __future__ import annotations

import base64
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from services.contracts import errors
from services.contracts.models import ApprovalClaims, ApprovalToken, Decision, RuleRef
from services.contracts.registry_support import identity as normalise_subject

TTL = timedelta(hours=24)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _canonical(claims: ApprovalClaims) -> bytes:
    return json.dumps(claims.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()


class TokenVault:
    """Issued tokens by reference. Only the deployment zone may call `redeem`."""

    def __init__(self):
        self._tokens: dict[str, ApprovalToken] = {}

    def put(self, token: ApprovalToken) -> str:
        ref = f"token:{uuid.uuid4()}"
        self._tokens[ref] = token
        return ref

    def redeem(self, ref: str) -> ApprovalToken:
        try:
            return self._tokens[ref]
        except KeyError:
            raise errors.NotFound("unknown approval reference") from None


class MemoryNonces:
    """Used-nonce set in this process's memory (tests, the inline demo). The deployed form is
    `pg_store.PostgresNonces`: the INSERT is the atomic consume, shared by every deploy worker."""

    def __init__(self):
        self._used: set[str] = set()

    def consume(self, nonce: str, rule_hash: str) -> bool:
        """True when this call is the first use."""
        if nonce in self._used:
            return False
        self._used.add(nonce)
        return True

    def seen(self, nonce: str) -> bool:
        return nonce in self._used


class MemoryApprovalState:
    """Distinct approvers and acknowledged guardrail flags per rule hash, in memory. Deployed form:
    `pg_store.PostgresApprovalState`, so the governance worker sees what the API recorded."""

    def __init__(self):
        self._approvers: dict[str, set[str]] = {}
        self._acked: dict[str, set[str]] = {}

    def add_approver(self, rule_hash: str, who: str) -> None:
        self._approvers.setdefault(rule_hash, set()).add(who)

    def approvers(self, rule_hash: str) -> list[str]:
        return sorted(self._approvers.get(rule_hash, set()))

    def acknowledge(self, rule_hash: str, flags: list[str]) -> None:
        self._acked.setdefault(rule_hash, set()).update(flags)

    def acknowledged(self, rule_hash: str) -> list[str]:
        return sorted(self._acked.get(rule_hash, set()))


class ApprovalService:
    def __init__(self, private_key: Ed25519PrivateKey, registry, vault: TokenVault, *,
                 engines: tuple[str, ...] = ("sandbox",), max_stage: str = "shadow", clock=lambda: datetime.now(UTC),
                 state=None):
        self._key, self.registry, self.vault = private_key, registry, vault
        self.engines, self.max_stage, self.clock = list(engines), max_stage, clock
        self.state = state if state is not None else MemoryApprovalState()   # approvers and acknowledged flags

    def _mint(self, case_id: str, ref: RuleRef, decision: Decision, principal, max_stage: str) -> str:
        if decision.decision != "approve":
            raise errors.PolicyViolation("tokens are issued for approvals only")
        if "approver" not in principal.roles or decision.approver != principal.subject:
            raise errors.PolicyViolation("only the approving subject with the approver role gets a token")
        if decision.rule_hash != ref.rule_hash:
            raise errors.Conflict("the decision is for a different rule hash")
        case = self.registry.get_case(case_id)
        who = normalise_subject(principal.subject)
        if who in (normalise_subject(case.requested_by), normalise_subject(case.author)):
            raise errors.PolicyViolation("maker-checker: requester or author cannot approve")
        self.state.add_approver(ref.rule_hash, who)
        now = self.clock()
        claims = ApprovalClaims(case_id=case_id, rule_id=ref.rule_id, version=ref.version, rule_hash=ref.rule_hash,
                                approver=principal.subject, role="approver", target_engines=self.engines,
                                max_stage=max_stage, issued_at=now, expires_at=now + TTL,
                                nonce=secrets.token_urlsafe(16))
        body = _canonical(claims)
        tok = ApprovalToken(token=f"{_b64(body)}.{_b64(self._key.sign(body))}", claims=claims)
        return self.vault.put(tok)

    def approvers_of(self, rule_hash: str) -> list[str]:
        """Distinct approvers (normalised ids) recorded for this rule hash: the gates' input (P9.2 S2)."""
        return self.state.approvers(rule_hash)

    def acknowledged_of(self, rule_hash: str) -> list[str]:
        return self.state.acknowledged(rule_hash)

    def acknowledge(self, case_id: str, ref: RuleRef, principal, flags: list[str]) -> None:
        """An approver (not the requester or author) acknowledges guardrail flags for this exact rule hash.
        The gates compare the impact report's flags with this set; nothing is acknowledged by default."""
        if "approver" not in principal.roles:
            raise errors.PolicyViolation("only an approver can acknowledge guardrail flags")
        case = self.registry.get_case(case_id)
        who = normalise_subject(principal.subject)
        if who in (normalise_subject(case.requested_by), normalise_subject(case.author)):
            raise errors.PolicyViolation("maker-checker: requester or author cannot acknowledge flags")
        if len(flags) > 50 or any(not isinstance(f, str) or len(f) > 200 for f in flags):
            raise errors.SchemaFailure("at most 50 flags of up to 200 characters")
        self.state.acknowledge(ref.rule_hash, flags)

    def issue(self, case_id: str, ref: RuleRef, decision: Decision, principal) -> str:
        return self._mint(case_id, ref, decision, principal, self.max_stage)

    def issue_stage(self, case_id: str, ref: RuleRef, decision: Decision, principal, stage: str,
                    required_approvers: int) -> str:
        """Canary or live authority (P9.2 review B2). Only after `required_approvers` DISTINCT approvers (the tier's
        number from the OPA gate) have each been issued an approval for this rule hash; none of them the requester or
        author. The count is held in memory, like the nonce set (a persistent store is needed for several workers)."""
        if stage not in ("canary", "live"):
            raise errors.SchemaFailure("stage tokens are for canary or live")
        if required_approvers < 1:
            raise errors.SchemaFailure("at least one approver is required")
        ref_tok = self._mint(case_id, ref, decision, principal, stage)
        have = len(self.state.approvers(ref.rule_hash))
        if have < required_approvers:
            raise errors.PolicyViolation(f"{stage} needs {required_approvers} distinct approvers, has {have}")
        return ref_tok


class TokenVerifier:
    """Deployment zone only. Holds the PUBLIC key and the used-nonce set (single use)."""

    def __init__(self, public_key: Ed25519PublicKey, leeway: timedelta = timedelta(seconds=10), nonces=None):
        """`leeway`: clock skew tolerated on the NOT-BEFORE bound only. The approval service and the deployment zone are
        separate processes (soon separate hosts) and a WSL2 laptop clock was measured stepping back by up to 6 s, so a
        token minted a moment ago must not look "not yet valid". Expiry is strict; signature, hash, engine and
        single use are unaffected."""
        self._pub = public_key
        self._nonces = nonces if nonces is not None else MemoryNonces()
        self.leeway = leeway

    def verify(self, token: ApprovalToken, expected_rule_hash: str, engine: str, now: datetime, *,
               consume: bool = True) -> ApprovalClaims:
        try:
            body_b64, sig_b64 = token.token.get_secret_value().split(".")
            body = _unb64(body_b64)
            self._pub.verify(_unb64(sig_b64), body)
            claims = ApprovalClaims.model_validate(json.loads(body))
        except (ValueError, InvalidSignature):
            raise errors.PolicyViolation("approval token is not validly signed") from None
        if claims.rule_hash != expected_rule_hash:
            raise errors.PolicyViolation("approval token is bound to a different rule hash")
        if engine not in claims.target_engines:
            raise errors.PolicyViolation("approval token does not cover this engine")
        if not claims.issued_at - self.leeway <= now < claims.expires_at:
            raise errors.PolicyViolation("approval token is expired or not yet valid")
        if consume:   # publish consumes; stage activation (consume=False) re-checks signature, hash, engine, expiry
            if not self._nonces.consume(claims.nonce, claims.rule_hash):   # atomic: the first caller wins
                raise errors.PolicyViolation("approval token was already used")
        elif self._nonces.seen(claims.nonce):
            raise errors.PolicyViolation("approval token was already used")
        return claims
