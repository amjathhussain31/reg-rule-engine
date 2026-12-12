# Gateway route rules (spec 9.2), the same rules as services/gateway/config.py `validate_config`, as data checks over
# the parsed routes.yaml: restricted data is never routable, a cloud model serves internal data only on a private
# endpoint, routes and agents reference known models and tasks, and every critic route offers a model outside some
# authoring family (so a critic can always exclude the author's family).
package regengine.gateway_routes

import rego.v1

deny contains sprintf("model %s lists restricted data", [mid]) if {
	some mid, m in input.models
	"restricted" in m.classes
}

deny contains sprintf("cloud model %s serves internal data without a private endpoint", [mid]) if {
	some mid, m in input.models
	m.location == "cloud"
	"internal" in m.classes
	not m.private_endpoint
}

deny contains sprintf("model %s uses unknown provider %s", [mid, m.provider]) if {
	some mid, m in input.models
	not input.providers[m.provider]
}

deny contains sprintf("route %s references unknown model %s", [task, mid]) if {
	some task, r in input.routes
	some mid in r.candidates
	not input.models[mid]
}

deny contains sprintf("agent %s is allowed unknown task %s", [aid, task]) if {
	some aid, a in input.agents
	some task in a.tasks
	not input.routes[task]
}

deny contains sprintf("critic route %s has a single model family", [task]) if {
	some task, r in input.routes
	endswith(task, "_critic")
	count({input.models[mid].family | some mid in r.candidates}) < 2
}

allow if count(deny) == 0
