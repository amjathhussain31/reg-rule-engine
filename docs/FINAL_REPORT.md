# Final evaluation report (2026-12-12)

Everything below was measured or run in the web VM unless it says NOT RUN. Source of truth for each line: `docs/PROGRESS.md`.

## Agent quality (live, Groq, 3 RBI samples, gold labels written by Claude: expert review pending)
| Metric | Result | Target | |
|---|---|---|---|
| Grounding (verbatim span passes `check_grounding`) | 100% | 100% | met |
| Critical-obligation recall | 100% | 95% | met |
| Precision | 50% | 90% | NOT met: most "extra" items are real finer-grained obligations the sparse gold set does not list; needs an expert-labelled full list |
| Applicability | 100% | | met (decided by rules, no model call) |
| Rule compile rate | 100% | | met |
| Rule semantic match | 0/1 | | NOT met: the drafted 8(a) rule misses the 8(b) higher limit; next step is to give the author sibling obligations |
Cost of the live run: 17 model calls, about 33k tokens. Models: author `openai/gpt-oss-120b`, critic `qwen/qwen3.8-27b` (different family).

## Deterministic core
DSL evaluators agree on differential and fuzz runs (`make fuzz`, last seeds 0 disagreements); backtests are
hash-identical on rerun and match an independent brute-force oracle (485/485, 777/777); a 100,000-record backtest
takes about 5 s. Latest `make test-fast` with Postgres 16 and OPA: 1088 passed, 3 skipped (Temporal download blocked).

## Critical scenarios (spec 16.3)
9 of 9 automated in `tests/scenarios/` and passing. Limits: #9 proves registry state and no double deployment only
(durable wait under Temporal NOT RUN); #7 failover uses fake adapters; #2 detection is not yet wired into the case workflow.

## Not run, or open (owner)
Docker stack (P0.4); Temporal workflow tests (skipped here and in CI); Keycloak login (console uses pasted tokens);
Postgres-backed API wiring; an LLM provider that meets ADR 0001 for bank data (Groq: public data only); expert review
of the gold set; image digests and the on-GitHub run of the new CI jobs. A final `invariant-guardian` and
`security-reviewer` pass over the whole system (P9.2) is the last step of the build.
