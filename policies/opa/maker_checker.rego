# Maker-checker (spec 10.1, invariant 4): the decider has the approver role and is neither the case's requester nor
# the rule's author. Identities are compared after lower-casing and dropping whitespace (the Python side also folds
# NFKC; OPA receives identities already NFKC-normalised by the caller).
package regengine.maker_checker

import rego.v1

default allow := false

norm(s) := lower(replace(s, " ", ""))

deny contains "actor lacks the approver role" if not "approver" in input.actor.roles

deny contains "requester cannot decide their own case" if norm(input.actor.id) == norm(input.case.requested_by)

deny contains "author cannot approve their own rule" if norm(input.actor.id) == norm(input.case.author)

deny contains "unknown decision" if not input.decision in {"approve", "reject", "changes"}

allow if count(deny) == 0
