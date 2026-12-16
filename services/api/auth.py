"""Authentication for the API (P7.2): Keycloak (OIDC) bearer tokens, or static service tokens for tests and tools.

OIDC: RS256/ES256 JWTs from the realm's JWKS (cached, refreshed on an unknown key id; any failure = not
authenticated: fail closed). Checked: signature, issuer, audience (`regengine-api`), expiry and not-before (60 s
leeway). Identity = the `sub` claim (a stable subject id, never a display name: closes the confusable-name gap of
P1.1), roles = `realm_access.roles`. MFA: `amr` must contain `otp` (or `mfa`) for a principal to act as approver;
otherwise the approver role is dropped from that request.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass

import jwt

KNOWN_ROLES = frozenset({"analyst", "policy_owner", "approver", "auditor", "admin"})
ALGS = ["RS256", "ES256"]


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: frozenset[str]
    mfa: bool = False
    username: str = ""                         # display only (preferred_username); identity is always `subject`
    inactive: frozenset[str] = frozenset()      # roles the user holds but that do not count in this session


class StaticTokens:
    """sha256(token) -> (subject, roles). Tests and service tools only."""

    def __init__(self, users: dict[str, tuple[str, list[str]]]):
        self.users = users

    def __call__(self, bearer: str) -> Principal | None:
        digest = hashlib.sha256(bearer.encode()).hexdigest()
        for h, (subject, roles) in self.users.items():
            if hmac.compare_digest(h, digest):
                return Principal(subject, frozenset(roles), mfa=True)
        return None


class OidcAuthenticator:
    def __init__(self, issuer: str, audience: str, fetch_jwks: Callable[[], dict], *, cache_s: int = 300,
                 min_refetch_s: int = 30, clock: Callable[[], float] = time.time):
        self.issuer, self.audience, self.fetch, self.cache_s, self.clock = issuer, audience, fetch_jwks, cache_s, clock
        self.min_refetch_s = min_refetch_s
        self._keys: dict[str, object] = {}
        self._at = -1e18

    def _refresh(self) -> None:
        jwks = self.fetch()
        keys = {}
        for k in jwks.get("keys", []):
            if k.get("use", "sig") == "sig" and k.get("kid"):
                keys[k["kid"]] = jwt.PyJWK.from_dict(k).key
        self._keys, self._at = keys, self.clock()

    def _key(self, kid: str):
        age = self.clock() - self._at
        # an unknown kid refetches at most every `min_refetch_s` (P9.2 review M3: a flood of random kids must not
        # become a flood of IdP requests); the cache itself still expires after `cache_s`
        if (kid not in self._keys and age >= self.min_refetch_s) or age > self.cache_s:
            try:
                self._refresh()
            except Exception:  # noqa: BLE001 - an unreachable IdP means nobody is authenticated
                return None
        return self._keys.get(kid)

    def __call__(self, bearer: str) -> Principal | None:
        try:
            kid = jwt.get_unverified_header(bearer).get("kid")
            key = self._key(kid) if kid else None
            if key is None:
                return None
            claims = jwt.decode(bearer, key, algorithms=ALGS, audience=self.audience, issuer=self.issuer, leeway=60,
                                options={"require": ["exp", "iat", "sub", "iss", "aud"]})
        except (jwt.PyJWTError, ValueError, TypeError, json.JSONDecodeError):
            return None
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            return None
        roles = {r for r in (claims.get("realm_access") or {}).get("roles", []) if r in KNOWN_ROLES}
        mfa = bool({"otp", "mfa", "hwk"} & set(claims.get("amr") or []))
        inactive: set[str] = set()
        if not mfa and "approver" in roles:
            roles.discard("approver")   # approvers must have used a second factor for THIS session
            inactive.add("approver")
        name = claims.get("preferred_username")
        return Principal(sub, frozenset(roles), mfa, name[:64] if isinstance(name, str) else "", frozenset(inactive))
