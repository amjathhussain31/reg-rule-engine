"""Create the three local Keycloak users (idempotent) and make the console client usable from the API's address.

    docker compose --profile app run --rm keycloak-users     (compose passes the passwords from `.env`; never in git)

Users: a requester (analyst role) and two approvers (approver role, must enrol an authenticator app on first login:
the API accepts the approver role only when the token's `amr` shows otp). Passwords come ONLY from the environment:
KC_REQUESTER_PASSWORD, KC_APPROVER1_PASSWORD, KC_APPROVER2_PASSWORD (14+ characters, realm password policy) and the
admin password KEYCLOAK_ADMIN_PASSWORD. Nothing is printed except user names.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("KEYCLOAK_URL", "http://keycloak:8080")
REALM = "regengine"
CONSOLE_URLS = os.environ.get("CONSOLE_URLS", "http://localhost:8000,http://localhost:5173").split(",")
# The TOTP policy must be complete: a realm imported with only `otpPolicyType` gets digits 0 and period 0, and the
# "configure authenticator" page then fails with "/ by zero" (found 2026-12-15). The realm file carries the same values;
# this repeats them because `--import-realm` skips a realm that already exists.
OTP_POLICY = {"otpPolicyType": "totp", "otpPolicyAlgorithm": "HmacSHA1", "otpPolicyDigits": 6, "otpPolicyPeriod": 30,
              "otpPolicyLookAheadWindow": 1, "otpPolicyInitialCounter": 0, "otpPolicyCodeReusable": False,
              "otpSupportedApplications": ["totpAppGoogleName", "totpAppMicrosoftAuthenticatorName",
                                           "totpAppFreeOTPName"]}
# Sessions: the console used to send people back to the sign-in page after 30 idle minutes (Keycloak default) and the
# token lived 5 minutes. A working day is 8 hours idle / 12 hours absolute, the access token 10 minutes (the console
# refreshes it in the background before it ends). Production values are the bank's security policy to decide.
SESSION = {"ssoSessionIdleTimeout": 28800, "ssoSessionMaxLifespan": 43200, "accessTokenLifespan": 600}
LOOK = {"loginTheme": "regengine", "displayName": "Live Rule Engine"}     # themes: deploy/keycloak/themes/regengine
REALM_SETTINGS = {**OTP_POLICY, **SESSION, **LOOK}
USERS = [  # username, env var of its password, group
    ("requester", "KC_REQUESTER_PASSWORD", "analysts"),
    ("approver1", "KC_APPROVER1_PASSWORD", "approvers"),
    ("approver2", "KC_APPROVER2_PASSWORD", "approvers"),
    ("auditor1", "KC_AUDITOR_PASSWORD", "auditors"),     # optional: only created when its password is set
]
OPTIONAL = {"KC_AUDITOR_PASSWORD"}


def call(method: str, path: str, token: str | None = None, body=None, form: dict | None = None):
    data = urllib.parse.urlencode(form).encode() if form else (json.dumps(body).encode() if body is not None else None)
    headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - operator-configured URL
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None), r.headers
    except urllib.error.HTTPError as e:
        return e.code, None, e.headers


def ensure_amr(t: str, client: dict) -> None:
    """The API accepts the approver role only when the access token's `amr` shows otp. Keycloak emits `amr` from a
    "reference" set on the authenticator executions of the browser flow plus the `oidc-amr-mapper` on the client."""
    code, execs, _ = call("GET", f"/admin/realms/{REALM}/authentication/flows/browser/executions", t)
    for e in execs or []:
        ref = {"auth-username-password-form": "pwd", "auth-otp-form": "otp"}.get(e.get("providerId"))
        if not ref:
            continue
        cfg = {"alias": f"amr-{ref}", "config": {"default.reference.value": ref, "default.reference.maxAge": "36000"}}
        if e.get("authenticationConfig"):
            code, _, _ = call("PUT", f"/admin/realms/{REALM}/authentication/config/{e['authenticationConfig']}", t,
                              {**cfg, "id": e["authenticationConfig"]})
        else:
            code, _, _ = call("POST", f"/admin/realms/{REALM}/authentication/executions/{e['id']}/config", t, cfg)
        print(f"amr reference {ref} on {e['providerId']}:", code)
    if not any(m.get("protocolMapper") == "oidc-amr-mapper" for m in client.get("protocolMappers", [])):
        code, _, _ = call("POST", f"/admin/realms/{REALM}/clients/{client['id']}/protocol-mappers/models", t,
                          {"name": "amr", "protocol": "openid-connect", "protocolMapper": "oidc-amr-mapper",
                           "config": {"access.token.claim": "true", "id.token.claim": "true"}})
        print("amr mapper on the console client:", code)


def main() -> int:
    needed = [v for _, v, _ in USERS] + ["KEYCLOAK_ADMIN_PASSWORD"]
    missing = [v for v in needed if not os.environ.get(v)]
    if missing:
        print("missing in .env:", ", ".join(missing))
        return 2
    for _ in range(60):   # Keycloak needs a while to start
        try:
            code, tok, _ = call("POST", "/realms/master/protocol/openid-connect/token", form={
                "grant_type": "password", "client_id": "admin-cli", "username": "admin",
                "password": os.environ["KEYCLOAK_ADMIN_PASSWORD"]})
            if code == 200:
                break
            if code in (400, 401):
                print("admin login refused: is KEYCLOAK_ADMIN_PASSWORD the one Keycloak was first started with?")
                return 1
        except OSError:
            pass
        time.sleep(3)
    else:
        print("Keycloak did not answer")
        return 1
    t = tok["access_token"]

    code, clients, _ = call("GET", f"/admin/realms/{REALM}/clients?clientId=regengine-console", t)
    if code != 200 or not clients:
        print("realm/client regengine-console not found (was the realm imported?)")
        return 1
    c = clients[0]
    c["redirectUris"] = sorted({f"{u}/*" for u in CONSOLE_URLS})
    c["webOrigins"] = sorted(CONSOLE_URLS)
    print("console client redirect URIs:", call("PUT", f"/admin/realms/{REALM}/clients/{c['id']}", t, c)[0])

    ensure_amr(t, c)

    code, realm, _ = call("GET", f"/admin/realms/{REALM}", t)
    if code == 200 and any(realm.get(k) != v for k, v in REALM_SETTINGS.items()):
        code = call("PUT", f"/admin/realms/{REALM}", t, {**realm, **REALM_SETTINGS})[0]
        print("realm settings repaired (OTP policy, session lifetimes, login theme):", code)
    else:
        print("realm settings ok (OTP 6 digits/30 s, session 8 h idle, theme regengine)")

    _, groups, _ = call("GET", f"/admin/realms/{REALM}/groups", t)
    gid = {g["name"]: g["id"] for g in groups}
    for name, var, group in USERS:
        if var in OPTIONAL and not os.environ.get(var):
            print(f"{name}: skipped ({var} not set; the Audit tab is then readable by nobody you can sign in as)")
            continue
        code, found, _ = call("GET", f"/admin/realms/{REALM}/users?username={name}&exact=true", t)
        if found and "--reset" in sys.argv:       # drop the user (and any half-finished authenticator) and recreate
            call("DELETE", f"/admin/realms/{REALM}/users/{found[0]['id']}", t)
            found = []
        if found:
            uid = found[0]["id"]
            state = "exists"
        else:
            body = {"username": name, "enabled": True, "emailVerified": True, "email": f"{name}@example.invalid",
                    "firstName": name, "lastName": "local",
                    "requiredActions": ["CONFIGURE_TOTP"] if group == "approvers" else []}
            code, _, h = call("POST", f"/admin/realms/{REALM}/users", t, body)
            if code != 201:
                print(f"{name}: create failed ({code})")
                return 1
            uid = h["Location"].rsplit("/", 1)[1]
            state = "created"
        code, _, _ = call("PUT", f"/admin/realms/{REALM}/users/{uid}/reset-password", t,
                          {"type": "password", "value": os.environ[var], "temporary": False})
        if code != 204:
            print(f"{name}: password refused ({code}); the realm policy wants 14+ characters and not the user name")
            return 1
        call("PUT", f"/admin/realms/{REALM}/users/{uid}/groups/{gid[group]}", t)
        print(f"{name}: {state}, group {group}, password set from .env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
