#!/usr/bin/env bash
# make run: bring up the whole application (Docker), wait until it answers, print where everything is.
#   MODELS=real|scripted   real = Groq through the gateway (needs LLM_API_KEY); scripted = fixed answers (demo only)
#   AUTH=oidc|dev          oidc = Keycloak login in the browser (default); dev = bearer tokens for terminal tools
set -euo pipefail
cd "$(dirname "$0")/.."
MODELS="${MODELS:-real}"; AUTH="${AUTH:-oidc}"
PY="${PY:-python3}"; [ -x .venv/bin/python ] && PY=.venv/bin/python
say() { printf '\n== %s\n' "$*"; }

say "checks"
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop (and check the Windows C: drive has free space)."; exit 1; }
"$PY" tools/run_preflight.py --models "$MODELS" || exit 2
if [ ! -f console/dist/index.html ]; then
  command -v node >/dev/null || { echo "Node 22 is needed once to build the console: see docs/RUN_FULL.md (Prerequisites)."; exit 1; }
  say "build the console"; make console
fi

say "generate local keys and tokens (.run/, git-ignored)"
"$PY" tools/run_bootstrap.py

[ "$AUTH" = dev ] && export AUTH_MODE=dev-tokens || export AUTH_MODE=oidc
PROFILES=(--profile app)
if [ "$MODELS" = scripted ]; then
  PROFILES+=(--profile scripted); export GATEWAY_URL=http://gateway-scripted:8000
  echo "MODELS=scripted: fixed answers instead of a model (demo only)"
fi

say "build the image and start the stack (the first build takes several minutes)"
docker compose "${PROFILES[@]}" build migrate
docker compose "${PROFILES[@]}" up -d

say "wait for the services"
wait_http() { # name url
  for _ in $(seq 1 90); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "$2" || true)
    [ "$code" != 000 ] && [ "$code" -lt 500 ] && { echo "  ok  $1"; return 0; }
    sleep 2
  done
  echo "  FAIL $1 ($2) did not answer; see: docker compose logs ${3:-$1}"; return 1
}
wait_http api http://127.0.0.1:8000/openapi.json api
wait_http gateway http://127.0.0.1:8001/healthz gateway
wait_http prometheus http://127.0.0.1:9090/-/ready prometheus
wait_http grafana http://127.0.0.1:3000/api/health grafana
wait_http keycloak http://127.0.0.1:8080/realms/regengine keycloak
wait_http temporal-ui http://127.0.0.1:8233 temporal

say "create the Keycloak users (idempotent)"
docker compose "${PROFILES[@]}" run --rm -T keycloak-users

cat <<MSG

The application is running (models: $MODELS, sign-in: $AUTH).
  Console (approval UI)  http://localhost:8000/        sign in as requester / approver1 / approver2 (passwords: your .env)
  Temporal UI            http://localhost:8233         namespace default: workflows case-<id>, rollout-<id>
  Grafana                http://localhost:3000         user admin, password GRAFANA_ADMIN_PASSWORD (.env)
  Prometheus             http://localhost:9090         Alerts tab
  Keycloak admin         http://localhost:8080         user admin, password KEYCLOAK_ADMIN_PASSWORD
Walkthrough: docs/RUN_FULL.md      Stop: make stop
MSG
