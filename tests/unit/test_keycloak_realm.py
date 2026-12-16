"""The realm import file must carry a COMPLETE OTP policy. With only `otpPolicyType` Keycloak 26 imports digits 0 and
period 0, and the approver's "configure authenticator" page fails with `/ by zero` (found 2026-12-15 on the laptop)."""
import json
from pathlib import Path

from tools import keycloak_users

REALM = json.loads((Path(__file__).parents[2] / "deploy" / "keycloak" / "regengine-realm.json").read_text())


def test_realm_file_has_a_complete_totp_policy():
    assert REALM["otpPolicyType"] == "totp"
    assert REALM["otpPolicyDigits"] in (6, 8) and REALM["otpPolicyPeriod"] > 0
    assert REALM["otpPolicyAlgorithm"].startswith("Hmac") and REALM["otpPolicyLookAheadWindow"] >= 0
    assert "totpAppGoogleName" in REALM["otpSupportedApplications"]


def test_the_user_script_repairs_the_same_policy_on_an_existing_realm():
    for key, value in keycloak_users.OTP_POLICY.items():
        assert REALM[key] == value, key


def test_approvers_are_forced_to_enrol_otp_and_nobody_else_is():
    needs = {name: group == "approvers" for name, _, group in keycloak_users.USERS}
    assert needs == {"requester": False, "approver1": True, "approver2": True, "auditor1": False}


def test_sessions_last_a_working_day_and_the_theme_is_set_in_file_and_repair_script():
    """The console went back to the sign-in page after 30 idle minutes; the realm must keep a day-long session."""
    for key, value in {**keycloak_users.SESSION, **keycloak_users.LOOK}.items():
        assert REALM[key] == value, key
    assert REALM["ssoSessionIdleTimeout"] >= 8 * 3600
    assert REALM["ssoSessionMaxLifespan"] >= REALM["ssoSessionIdleTimeout"]
    assert REALM["accessTokenLifespan"] >= 300
