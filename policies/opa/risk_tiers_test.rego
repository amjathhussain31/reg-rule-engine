package regengine.risk_tiers_test

import data.regengine.risk_tiers as rt
import rego.v1

test_low if {
	rt.tier == "low" with input as {"guardrail_flags": [], "risk_inputs": {}}
	rt.required_approvals == 1 with input as {"guardrail_flags": [], "risk_inputs": {}}
}

test_volume_flag_is_high_and_needs_two if {
	rt.tier == "high" with input as {"guardrail_flags": ["VOLUME_3X"], "risk_inputs": {}}
	rt.required_approvals == 2 with input as {"guardrail_flags": ["VOLUME_3X"], "risk_inputs": {}}
}

test_other_flag_is_medium if rt.tier == "medium" with input as {"guardrail_flags": ["LOW_SAMPLE"], "risk_inputs": {}}

test_new_critical_rule_is_high if rt.tier == "high" with input as {"guardrail_flags": [], "risk_inputs": {"new_rule": true, "critical": true}}

test_critic_high_is_high if rt.tier == "high" with input as {"guardrail_flags": [], "risk_inputs": {"critic_high": 1}}
