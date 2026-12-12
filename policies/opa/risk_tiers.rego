# Risk tiers (spec 10.1, 10.3): higher tiers need more approvals. HIGH when a blocking guardrail flag is present,
# the rule is new for a critical obligation, or the critic raised a high finding; MEDIUM when any other flag or risk
# is present; LOW otherwise. HIGH needs two distinct approvers.
package regengine.risk_tiers

import rego.v1

blocking := {"VOLUME", "SEGMENT", "NOT_CROSS_CHECKED", "UNBACKTESTABLE"}

high_reasons contains f if {
	some f in input.guardrail_flags
	some b in blocking
	contains(f, b)
}

high_reasons contains "critic raised a high finding" if input.risk_inputs.critic_high > 0

high_reasons contains "new rule for a critical obligation" if {
	input.risk_inputs.new_rule
	input.risk_inputs.critical
}

tier := "high" if count(high_reasons) > 0

tier := "medium" if {
	count(high_reasons) == 0
	count(input.guardrail_flags) > 0
}

tier := "low" if {
	count(high_reasons) == 0
	count(input.guardrail_flags) == 0
}

required_approvals := 2 if tier == "high"

required_approvals := 1 if tier != "high"
