# Run it on your laptop

One command drives a circular all the way to a live rule and back: `make demo`.

**What was verified where** (be honest with yourself about this table):

| Part | Status |
|---|---|
| `make demo-inline` (no Docker, no Temporal): every stage below, through the real HTTP API | **Ran** in the build VM, and runs in CI as `tests/integration/test_demo_inline.py` |
| `make demo` (Docker stack + real Temporal workflows) | **NOT RUN.** The build VM has no Docker and cannot download the Temporal server. Expect to hit a first-run problem; the fixes for the likely ones are in "When something fails". |
| The Temporal rollout workflows (`RolloutWorkflow`, `RollbackWorkflow`) | Tests written (`tests/integration/test_rollout_workflow.py`), **NOT RUN** until CI or your machine runs them |
| Console UI (React) against the demo | **NOT RUN** with this demo (the console's own browser test ran in CI on an earlier build) |
| Grafana / Prometheus | Start, but show nothing: no metrics exporter exists yet (only JSON at `/v1/metrics`) |

## Requirements
Estimates, not measurements (nobody has run the full stack yet):
- **OS:** macOS, Linux or Windows with WSL2.
- **Docker:** Docker Engine/Desktop 24 or newer with the Compose v2 plugin (`docker compose version` must work). Not needed for `make demo-inline`.
- **RAM:** 8 GB free is comfortable (Postgres, Temporal dev server, OPA, Prometheus, Grafana, plus the demo process). 4 GB may work.
- **Disk:** about 4 GB for the images, 1 GB for Python packages.
- **Python 3.12** (the project targets 3.12; 3.13 is untested). **Node 22** only if you want the web console.
- Internet for the first run (image pulls, `pip`). The demo itself needs no API key and calls no model provider.
- Free ports: 5432, 7233, 8233, 8181, 9090, 3000 and 8000 (all bound to 127.0.0.1).

## Step by step

```bash
git clone https://github.com/amjathhussain31/reg-rule-engine.git && cd reg-rule-engine
python3.12 -m venv .venv && source .venv/bin/activate
make install                    # hash-pinned install from requirements-dev.lock
```
Expected: pip installs about 50 packages and ends with `Successfully installed ... reg-rule-engine-0.1.0`.

Optional but recommended, the approval console (needs Node 22):
```bash
cd console && npm ci && npm run build && cd ..
```
Expected: `built in ...s`; a `console/dist` folder exists. Without it the demo still runs and the API serves no UI.

### A. No Docker: `make demo-inline`
```bash
make demo-inline
```
Needs the `opa` binary for the real Rego policy (`brew install opa`, or download v1.23.1 from the OPA releases page). Without it the demo prints a WARNING and uses a Python stub of the maker-checker rule.

Expected output (abridged; ran in the build VM):
```
[01] seed 6,000 synthetic transactions as a pinned, hashed snapshot (no real data)
[02] submit the circular as analyst 'ana': RBI e-mandate framework ...
     HTTP 202: {'case_id': 'demo-case', 'status': 'PendingApproval'}
[03] pipeline: ingest -> applicability -> extraction -> policy mapping -> rule draft -> validate -> backtest -> pack
     circular status: live; applicability: applies
     14 obligations, each with a verbatim span (grounding checked)
     backtest on snapshot:demo: 6000 records, 316 fires (rate 0.052667), guardrail flags: none
[04] maker-checker: the requester 'ana' (even holding the approver role) tries to approve her own case
     HTTP 403: requester cannot decide their own case
[05] first approver 'asha' approves exactly this rule hash
[06] second approver 'ravi' grants canary and live authority ...
[07] start the rollout ...   stage=shadow -> canary-1 -> canary-10 -> canary-50 -> live  state=completed
[08] rollback by a human ('ravi'): ...  engine pointer now: None; artefact still stored: True
[09] audit trail   hash chain verifies: True; 45 events
[10] open these    (URLs and demo tokens)
DEMO COMPLETE  (serving; Ctrl-C to stop)
```
Rule ids and hashes differ per run; the numbers above are stable (same seed).

### B. With Docker and Temporal: `make demo`
```bash
make demo
```
It will, in order: check Docker is running, `docker compose up -d postgres temporal opa prometheus grafana` (first run pulls images: several minutes), wait until each is ready, run `alembic upgrade head`, then do the same stages as above, but the case and rollout run as **Temporal workflows** (real timers: the rollout takes about 30 seconds; the plan is `tools/demo_local.py: PLAN`). It then keeps serving.

Open (printed at the end):
| What | URL |
|---|---|
| Approval console | http://127.0.0.1:8000/ (paste a demo token, e.g. `demo-asha`) |
| API docs | http://127.0.0.1:8000/docs |
| Temporal UI | http://localhost:8233 (workflows `case-demo-case`, `rollout-demo-case`, `rollback-demo-case`) |
| Grafana | http://localhost:3000, user `admin`, password = `$GRAFANA_ADMIN_PASSWORD` (the demo sets `demo-only-change-me` if unset). Empty dashboards, see above |
| Prometheus | http://localhost:9090 |

Stop: Ctrl-C, then `docker compose down` (add `-v` to delete the database and Temporal history).

## Tests with the database (the ~290 tests that skip without Postgres)
```bash
make up            # postgres, temporal, opa, ... (Docker)
make test-db       # fast suite + DB tests: 1121+ passed on the owner's laptop, 5 skipped
```
`make test-db` creates a separate database `regengine_test` on the compose Postgres and reads the password from the
running container, so nothing secret is written anywhere. The tests create and drop schemas and run a backup/restore
drill: never point `DATABASE_URL` at the database the application uses. To run pytest by hand, export
`DATABASE_URL=postgresql+psycopg://regengine:<POSTGRES_PASSWORD>@localhost:5432/regengine_test` (and
`REGENGINE_REQUIRE_DB=1` to make a skipped DB test fail instead).

## What the demo is and is not
- **Real:** PDF ingestion of the RBI e-mandate sample, grounding checks, rule compiler, both rule evaluators, a pinned and hashed backtest, maker-checker through OPA, Ed25519 approval tokens bound to the rule hash, the staged rollout controller with monitors and verified rollback, the hash-chained audit log.
- **Scripted:** the model answers (extraction, mapping, rule authoring, critic) are canned fixtures: deterministic, offline, no key. For live model runs see `python tools/agents_eval.py` (needs `LLM_API_KEY`).
- **Synthetic:** all transactions are generated. The "bank rule engine" is the sandbox engine.
- **One process:** API, workers, token vault and engine share memory. This is fine on a laptop and wrong for production: see "Splitting the workers" in `docs/RUNBOOKS.md`.
- **Demo-only choices:** the monitor tolerance is widened to 90% because a 1% to 50% canary of 6,000 synthetic customers is a tiny, clustered sample (at the default 25% the monitor halted the rollout during development, which is the safeguard working). The database user is the owner role, not the least-privilege `regengine_runtime` role.

## When something fails
| Symptom | Fix |
|---|---|
| `the Docker daemon is not running` | Start Docker Desktop / `sudo systemctl start docker`, or use `make demo-inline` |
| `error getting credentials` / image pull denied | `docker logout`, retry; or you are offline/behind a proxy: configure Docker's proxy |
| `GRAFANA_ADMIN_PASSWORD` is required | Only if you run `docker compose` by hand: `export GRAFANA_ADMIN_PASSWORD=anything` |
| `port is already allocated` (5432, 3000, 7233, 8000...) | Stop the other program, or `make demo` with `--port 8001` for the API: `PYTHONPATH=. python tools/demo_local.py --port 8001` |
| `temporal did not become ready` | `docker compose logs temporal`; first start can take a minute. Image `temporalio/temporal:1.10.2` must have pulled |
| `migrations failed: ... extension "vector"` | The Postgres image must be `pgvector/pgvector`; `docker compose down -v` then retry so the init script runs |
| `migrations failed: password authentication failed` | You changed `POSTGRES_PASSWORD` after the first start: `docker compose down -v`, or export the same value for the demo |
| `could not connect the Temporal workers` | Temporal is up but not on `localhost:7233`; set `TEMPORAL_ADDRESS` |
| Rollout ends `halted`/`rolled_back` with an alert-rate breach | The monitor did its job on a noisy sample; rerun. If it repeats, report the printed rates |
| `opa` WARNING in inline mode | Install OPA 1.23.1 to exercise the real policy (optional for the demo) |
| `pip` hash mismatch | You are not on Python 3.12 or the lock is stale: use 3.12, or `make lock` after editing `pyproject.toml` |
| Console shows "not built" | `cd console && npm ci && npm run build`, restart the demo |
| `/audit` or the console audit tab errors on the Docker backend | Known gap: the Postgres audit log has no events reader yet; the demo prints the chain check instead |
