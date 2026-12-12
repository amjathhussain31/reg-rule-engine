package regengine.gateway_routes_test

import data.regengine.gateway_routes as gr
import rego.v1

cfg := {
	"providers": {"groq": {}},
	"models": {
		"strong": {"provider": "groq", "family": "a", "location": "cloud", "classes": ["public"], "private_endpoint": false},
		"fast": {"provider": "groq", "family": "b", "location": "cloud", "classes": ["public"], "private_endpoint": false},
	},
	"routes": {"extraction": {"candidates": ["strong"]}, "extraction_critic": {"candidates": ["fast", "strong"]}},
	"agents": {"extractor": {"tasks": ["extraction"]}, "critic": {"tasks": ["extraction_critic"]}},
}

test_good_config if gr.allow with input as cfg

test_restricted_never if not gr.allow with input as json.patch(cfg, [{"op": "add", "path": "/models/strong/classes/-", "value": "restricted"}])

test_internal_needs_private_endpoint if not gr.allow with input as json.patch(cfg, [{"op": "add", "path": "/models/strong/classes/-", "value": "internal"}])

test_unknown_model_in_route if not gr.allow with input as json.patch(cfg, [{"op": "add", "path": "/routes/extraction/candidates/-", "value": "ghost"}])

test_unknown_task_for_agent if not gr.allow with input as json.patch(cfg, [{"op": "add", "path": "/agents/extractor/tasks/-", "value": "deploy"}])

test_single_family_critic if not gr.allow with input as json.patch(cfg, [{"op": "replace", "path": "/routes/extraction_critic/candidates", "value": ["strong"]}])
