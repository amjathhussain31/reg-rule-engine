package regengine.maker_checker_test

import data.regengine.maker_checker as mc
import rego.v1

base := {"case": {"requested_by": "maker", "author": "agent:rule-author"},
	"actor": {"id": "checker", "roles": ["approver"]}, "decision": "approve"}

test_independent_approver_allowed if mc.allow with input as base

test_requester_denied if not mc.allow with input as object.union(base, {"actor": {"id": "Maker", "roles": ["approver"]}})

test_author_denied if not mc.allow with input as object.union(base, {"actor": {"id": "agent:rule-author", "roles": ["approver"]}})

test_role_required if not mc.allow with input as object.union(base, {"actor": {"id": "checker", "roles": ["analyst"]}})

test_whitespace_trick_denied if not mc.allow with input as object.union(base, {"actor": {"id": " ma ker", "roles": ["approver"]}})

test_unknown_decision_denied if not mc.allow with input as object.union(base, {"decision": "yolo"})
