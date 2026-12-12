package regengine.prod_gates_test

import data.regengine.prod_gates as pg
import rego.v1

shadow := {"target_stage": "shadow", "rule": {}, "guardrail_flags": [], "acknowledged_flags": [],
	"approvers": ["checker"], "risk_inputs": {}}

test_shadow_with_one_approval if pg.allow with input as shadow

test_no_approval_no_shadow if not pg.allow with input as object.union(shadow, {"approvers": []})

test_canary_needs_shadow if not pg.allow with input as object.union(shadow, {"target_stage": "canary"})

test_canary_after_shadow if pg.allow with input as object.union(shadow, {"target_stage": "canary", "rule": {"shadow_completed": true}})

test_live_needs_canary if not pg.allow with input as object.union(shadow, {"target_stage": "live", "rule": {"shadow_completed": true}})

test_flag_must_be_acknowledged if {
	i := object.union(shadow, {"target_stage": "canary", "rule": {"shadow_completed": true}, "guardrail_flags": ["LOW_SAMPLE"]})
	not pg.allow with input as i
	pg.allow with input as object.union(i, {"acknowledged_flags": ["LOW_SAMPLE"]})
}

test_high_tier_needs_two_distinct_approvers if {
	i := object.union(shadow, {"target_stage": "canary", "rule": {"shadow_completed": true},
		"guardrail_flags": ["VOLUME_3X"], "acknowledged_flags": ["VOLUME_3X"]})
	not pg.allow with input as i
	not pg.allow with input as object.union(i, {"approvers": ["a", "A"]})
	pg.allow with input as object.union(i, {"approvers": ["a", "b"]})
}
