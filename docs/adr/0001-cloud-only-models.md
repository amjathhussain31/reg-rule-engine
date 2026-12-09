# ADR 0001: Cloud-only models (revises D5)

- Status: Accepted (2026-12-08, owner decision)
- Revises: Master Context D5 ("local and cloud LLMs behind a policy gateway")

## Context
The solution is built by one person. Running local models needs a GPU host, a model server (vLLM or Ollama),
model selection, upgrades and monitoring, and local models are likely to trail cloud models on the hardest
steps (obligation extraction, rule authoring). The goal is to reach a working, production-ready solution fast.

## Options
| | Cloud-only (one provider, two model tiers) | Hybrid (local for internal data, cloud for public) |
|---|---|---|
| Build speed | Fastest: no GPU, no model server, one API key | Slower: GPU host, model server, two sets of models to evaluate |
| Quality on hard steps | Best available models | Internal-data steps limited by local model quality |
| Operations | Provider runs the models | You run, patch and monitor model servers |
| Data protection | Internal policies leave the bank's network, so it needs a contracted zero-retention, in-region endpoint | Internal data never leaves the network |
| Production fit | Fine where the bank approves the provider; blocked where it forbids external processing | Fits strict banks out of the box |
| Lock-in | Low: OpenAI-compatible adapter, provider swap is config | Low |

## Decision
Cloud-only. One provider with two model tiers (strong for extraction, mapping and authoring; fast for
applicability, critics and narrative). Configuration: `policies/models/routes.yaml`, `deployment_mode:
private_endpoint`.

## What does not change
- Every model call goes through the gateway; agents never hold provider keys.
- Data-class labels stay on every artefact; `restricted` data (raw transactions) never reaches any model.
- `private_endpoint: true` may only be set after confirming in the provider contract: zero data retention, no
  training on our data, and hosting in a region the bank approves.
- The local provider adapter stays in the code (OpenAI-compatible), so hybrid is a config change plus a parity run.

## Consequences
- P3 shrinks: no local runtime, no GPU.
- Critic independence is weaker: the critic is a different model tier from the same provider, not a different
  model family. Mitigated by deterministic grounding, schema validation and human approval. Adding a second
  provider for critics later is a config change.
- Revisit (move to hybrid) if a target bank forbids sending internal policies to any external processor.
