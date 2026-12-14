#!/usr/bin/env bash
# PreToolUse (Edit|Write|NotebookEdit). Two tiers:
#   deny -> secrets and generated files: never edited by Claude
#   ask  -> invariant-bearing files: a human must approve each edit
set -euo pipefail
INPUT=$(cat)
FILE=$(printf '%s' "$INPUT" | jq -r '.tool_input.file_path // .tool_input.notebook_path // empty')
[ -z "$FILE" ] && exit 0
ROOT="${CLAUDE_PROJECT_DIR:-$(pwd)}"
REL="${FILE#"$ROOT"/}"

decide() {  # $1 = deny|ask, $2 = reason
  jq -cn --arg d "$1" --arg r "$2" \
    '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:$d,permissionDecisionReason:$r}}'
  exit 0
}

case "$REL" in
  .env|.env.*|*/.env|*/.env.*)
    [ "$REL" = ".env.example" ] || decide deny "Secrets file $REL is off-limits. Edit .env.example and tell the owner instead." ;;
  *.pem|*.key|*id_rsa*|*credentials*.json)
    decide deny "Credential file $REL is off-limits." ;;
  schemas/*.schema.json)
    decide deny "schemas/ is generated. Change the Pydantic model, then run: make schemas" ;;
  .git/*)
    decide deny "Never edit .git internals." ;;
esac

case "$REL" in
  services/rules/dsl/canonical.py|services/rules/dsl/compile_sql.py|services/rules/dsl/evaluate.py|\
  services/rules/dsl/fields.py|services/rules/dsl/check.py|\
  services/gateway/policy.py|services/gateway/config.py|services/registry/labels.py|\
  services/registry/models.py|services/workflow/temporal/workflows.py|\
  tests/differential/*|tests/unit/test_schema_canonical.py|tests/unit/test_semantics.py|\
  tests/integration/test_gateway.py|policies/*|.claude/settings.json|.claude/hooks/*)
    decide ask "Invariant-bearing file ($REL). Approve only if the change keeps every invariant in CLAUDE.md and the plan says why. DSL semantics changes go through /dsl-change." ;;
esac
exit 0
