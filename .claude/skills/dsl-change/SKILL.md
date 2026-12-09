---
name: dsl-change
description: Procedure for any change to DSL syntax or semantics (grammar, types, functions, aggregates, NULL handling, windows, canonical form, hash). Use whenever rule meaning could change.
argument-hint: "[what is changing]"
---

A DSL change can silently change what an approved rule does in production. Follow every step for: **$ARGUMENTS**

1. Write the new semantics into Master Context section 6 first (grep for "## 6. Rule DSL"). Show the owner the
   exact wording and wait for approval.
2. Change **both** evaluators: `compile_sql.py` and `evaluate.py`. Keep them independent: do not share logic.
3. Add semantic tests in `tests/unit/test_semantics.py` that assert through `tests.helpers.fires` (both evaluators).
4. Add or extend a mutation test in `tests/differential/test_differential.py` that fails if the new behaviour
   is implemented wrongly in SQL.
5. Run `make test` and `make fuzz SEED=<new random number>` twice with different seeds. Zero disagreements.
6. If canonical form or hash input changed: bump `dsl_version`, keep v1 readable, update the golden hash test,
   and warn the owner that every stored approval is invalidated.
7. Regenerate schemas with `make schemas` if models changed.
8. Record an ADR in `docs/adr/` describing the change and why.
