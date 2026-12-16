"""P7.2: Keycloak OIDC bearer tokens: signature, issuer, audience, expiry, roles, MFA for approvers, fail closed."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from services.api.auth import OidcAuthenticator

ISS, AUD = "https://idp.example/realms/regengine", "regengine-api"


def keypair(kid):
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(k.public_key()))
    return k, {**jwk, "kid": kid, "use": "sig", "alg": "RS256"}


KEY, JWK = keypair("k1")
OTHER, OTHER_JWK = keypair("k2")


def token(key=KEY, kid="k1", **over):
    now = int(time.time())
    claims = {"iss": ISS, "aud": AUD, "sub": "f3b9-uuid-of-alice", "iat": now, "exp": now + 300,
              "realm_access": {"roles": ["approver", "analyst", "superuser"]}, "amr": ["pwd", "otp"]}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def auth(keys=(JWK,), **kw):
    calls = []

    def fetch():
        calls.append(1)
        return {"keys": list(keys)}
    a = OidcAuthenticator(ISS, AUD, fetch, **kw)
    a.calls = calls
    return a


def test_valid_token_gives_subject_known_roles_and_mfa():
    p = auth()(token())
    assert p.subject == "f3b9-uuid-of-alice" and p.roles == {"approver", "analyst"} and p.mfa


def test_approver_role_needs_a_second_factor():
    p = auth()(token(amr=["pwd"]))
    assert "approver" not in p.roles and "analyst" in p.roles and not p.mfa


@pytest.mark.parametrize("bad", [
    {"iss": "https://evil/realms/regengine"}, {"aud": "other-api"}, {"exp": int(time.time()) - 3600},
    {"sub": None}, {"exp": None},
])
def test_wrong_issuer_audience_expired_or_missing_claims_are_refused(bad):
    assert auth()(token(**bad)) is None


def test_forged_signature_unknown_kid_garbage_and_alg_none_are_refused():
    a = auth()
    assert a(token(key=OTHER, kid="k1")) is None           # signed with another key under a known kid
    assert a(token(key=OTHER, kid="k2")) is None           # unknown kid even after a refresh
    assert a("not.a.jwt") is None
    none = jwt.encode({"iss": ISS, "aud": AUD, "sub": "x", "exp": int(time.time()) + 60, "iat": 1}, None,
                      algorithm="none", headers={"kid": "k1"})
    assert a(none) is None


def test_key_rotation_refreshes_the_jwks_and_an_unreachable_idp_fails_closed():
    keys, now, fetched = [JWK], [1000.0], []
    a = OidcAuthenticator(ISS, AUD, lambda: fetched.append(1) or {"keys": list(keys)}, clock=lambda: now[0])
    assert a(token()) is not None
    keys.append(OTHER_JWK)
    assert a(token(key=OTHER, kid="k2")) is None            # unknown kid inside the 30 s throttle: no IdP request
    assert len(fetched) == 1
    now[0] += 31
    assert a(token(key=OTHER, kid="k2")) is not None        # new kid after the throttle -> refetch
    for _ in range(50):
        assert a(token(key=OTHER, kid="nope")) is None      # a flood of random kids costs at most one more fetch
    assert len(fetched) == 2
    broken = OidcAuthenticator(ISS, AUD, lambda: (_ for _ in ()).throw(OSError("idp down")))
    assert broken(token()) is None


def test_realm_export_defines_the_roles_and_a_bearer_only_api_client():
    from pathlib import Path
    realm = json.loads((Path(__file__).resolve().parents[2] / "deploy/keycloak/regengine-realm.json").read_text())
    assert {r["name"] for r in realm["roles"]["realm"]} == {"analyst", "policy_owner", "approver", "auditor", "admin"}
    api = next(c for c in realm["clients"] if c["clientId"] == AUD)
    assert api["bearerOnly"] is True
    console = next(c for c in realm["clients"] if c["clientId"] == "regengine-console")
    assert console["publicClient"] and not console["implicitFlowEnabled"] and not console["directAccessGrantsEnabled"]
    assert realm["users"] == []


def test_an_approver_without_a_one_time_code_is_reported_as_inactive_not_silently_dropped():
    """The profile in the console shows it, so the person knows to sign in again with their authenticator code."""
    p = auth()(token(amr=["pwd"], preferred_username="approver1"))
    assert p.username == "approver1" and p.inactive == {"approver"} and "approver" not in p.roles
    ok = auth()(token(preferred_username="approver1"))
    assert ok.inactive == frozenset() and "approver" in ok.roles
