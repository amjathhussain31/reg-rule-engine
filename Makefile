.PHONY: up down app test test-fast fuzz lint schemas check-schemas compose-lint opa-test
PY ?= python3

up:            ## start the infrastructure stack
	docker compose up -d
down:
	docker compose down
app:           ## infrastructure + gateway + workers
	docker compose --profile app up -d --build
test-fast:     ## everything except the 100k-record differential and fuzz runs
	$(PY) -m pytest -m "not slow" -q
OPA ?= opa
opa-test:      ## Rego policy tests: make opa-test OPA=/path/to/opa
	$(OPA) test policies/opa -v

test:          ## full suite
	$(PY) -m pytest -q
fuzz:          ## differential fuzzing with a fresh seed: make fuzz SEED=123
	PYTHONPATH=. $(PY) tools/fuzz_run.py $(or $(SEED),1) 400 8000
lint:
	ruff check .
schemas:
	PYTHONPATH=. $(PY) tools/export_schemas.py
check-schemas:
	PYTHONPATH=. $(PY) tools/export_schemas.py --check
compose-lint:
	PYTHONPATH=. $(PY) tools/check_compose.py
