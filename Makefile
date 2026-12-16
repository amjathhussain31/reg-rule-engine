.PHONY: clean-workflows run stop console feed-spike feed-normal up down app test test-fast fuzz lint schemas check-schemas compose-lint opa-test lock install demo demo-inline
PY ?= python3

install:       ## install from the hash-pinned lock (use a Python 3.12 virtualenv)
	pip install --require-hashes -r requirements-dev.lock && pip install --no-deps -e .
lock:          ## regenerate requirements*.lock after changing pyproject.toml dependencies (needs pip-tools)
	pip-compile --generate-hashes --quiet --strip-extras -o requirements.lock pyproject.toml
	pip-compile --generate-hashes --quiet --strip-extras --extra dev -o requirements-dev.lock pyproject.toml
demo:          ## one-command demo on the Docker stack (needs Docker; see docs/RUN_LOCAL.md)
	PYTHONPATH=. $(PY) tools/demo_local.py --backend temporal
demo-inline:   ## the same demo without Docker or Temporal (in-process)
	PYTHONPATH=. $(PY) tools/demo_local.py --backend inline
up:            ## start the infrastructure stack
	docker compose up -d
down:
	docker compose down
app:           ## infrastructure + gateway + workers
	docker compose --profile app up -d --build
test-fast:     ## everything except the 100k-record differential and fuzz runs
	$(PY) -m pytest -m "not slow" -q
OPA ?= opa
test-db:       ## fast suite WITH the database tests (compose Postgres must be up: make up); uses its own regengine_test DB
	PY=$(PY) tools/test_db.sh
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

console:       ## build the approval console (needs Node 22): served by the API from console/dist
	cd console && npm ci --no-audit --no-fund && npm run build

feed-spike:    ## demo: make the synthetic traffic drift (a running rollout should halt itself)
	docker compose exec -T worker-deploy sh -c "echo spike > /app/var/feed/mode"
feed-normal:   ## demo: back to normal synthetic traffic
	docker compose exec -T worker-deploy sh -c "echo normal > /app/var/feed/mode"

clean-workflows:  ## terminate RUNNING test/demo Temporal workflows only (DRY=1 to preview); see tools/clean_workflows.py
	$(PY) tools/clean_workflows.py $(if $(DRY),--dry)

run:           ## the whole application on Docker: MODELS=real|scripted AUTH=oidc|dev (see docs/RUN_FULL.md)
	PY=$(PY) ./tools/run_full.sh
stop:          ## stop every container of the application; data volumes are kept
	docker compose --profile app --profile scripted down
