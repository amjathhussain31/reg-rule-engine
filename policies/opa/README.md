Rego policies (spec 10.1), tested with `opa test policies/opa` (`make opa-test`), run in CI and at runtime
(`services/governance/gates.py` evaluates them through the `opa` binary or an OPA server).

- `maker_checker.rego`: approver role; not the requester; not the author.
- `risk_tiers.rego`: low / medium / high tier and the number of distinct approvers each needs.
- `prod_gates.rego`: no canary/live without shadow (and live without canary); guardrails acknowledged; enough approvers.
- `gateway_routes.rego`: the gateway route rules of `policies/models/routes.yaml`, also checked in CI.
