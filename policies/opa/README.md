OPA policies land here (maker_checker.rego, risk_tiers.rego, prod_gates.rego, gateway_routes.rego) in WP9.
Sprint 1 enforces the maker-checker rule inside the Temporal update validator and the route rules in
services/gateway/config.py; both are re-expressed as Rego in WP9 so CI and runtime share one policy source.
