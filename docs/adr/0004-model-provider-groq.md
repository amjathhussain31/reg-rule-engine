# ADR 0004: Model provider is Groq

- Status: Accepted (2026-12-10, owner decision: "use Groq as the provider")
- Builds on: ADR 0001 (cloud-only, one provider, two tiers)

## Decision
Groq, through its OpenAI-compatible API (`https://api.groq.com/openai`), key in `LLM_API_KEY` (environment, never in git).
Tiers from two model families, so a critic can run with `X-Exclude-Families` = the author's family:
- `cloud-strong` = `openai/gpt-oss-120b` (family `openai-gpt-oss`): extraction, mapping, rule authoring.
- `cloud-fast` = `qwen/qwen3.8-27b` (family `qwen`): applicability, critics, narrative.
(Model names were chosen by Claude from the 11 models the key could list on 2026-12-10; the owner can swap them in
`policies/models/routes.yaml`; the parity harness (P3.6) is how to compare.)

## What is NOT decided or confirmed (open for the owner)
Zero data retention, no training on our data and an approved hosting region are NOT confirmed for this account. So the
models are configured `classes: [public]`, `private_endpoint: false`: INTERNAL data finds no eligible model and the
gateway answers `policy_unavailable` (fail closed). To allow INTERNAL data, confirm those three points in the provider
terms for the account in use, then set `private_endpoint: true` and add `internal` to `classes` (a guarded policy file).
Restricted data never reaches any model regardless.

## Consequences
- Circulars and other PUBLIC artefacts can use real models now; internal policy text cannot until the above is confirmed.
- Critic independence is better than ADR 0001 assumed (different families), still the same provider.
- Provider swap stays a config change.
