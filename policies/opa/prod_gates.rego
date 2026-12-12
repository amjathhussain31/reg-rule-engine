# Production gates (spec 10.1, 8.4): no canary or live without a completed shadow period; every guardrail flag must be
# explicitly acknowledged; enough DISTINCT approvers for the tier; shadow needs one approval only.
package regengine.prod_gates

import data.regengine.risk_tiers
import rego.v1

default allow := false

stages := ["shadow", "canary", "live"]

required := risk_tiers.required_approvals

deny contains "unknown target stage" if not input.target_stage in stages

deny contains "canary or live needs a completed shadow period" if {
	input.target_stage in {"canary", "live"}
	not input.rule.shadow_completed
}

deny contains "live needs a completed canary" if {
	input.target_stage == "live"
	not input.rule.canary_completed
}

deny contains sprintf("guardrail %s not acknowledged", [f]) if {
	input.target_stage in {"canary", "live"}
	some f in input.guardrail_flags
	not f in input.acknowledged_flags
}

deny contains sprintf("needs %d distinct approvers, has %d", [required, n]) if {
	input.target_stage in {"canary", "live"}
	n := count({lower(a) | some a in input.approvers})
	n < required
}

deny contains "needs one approval" if count(input.approvers) == 0

allow if count(deny) == 0
