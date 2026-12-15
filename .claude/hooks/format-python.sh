#!/usr/bin/env bash
# PostToolUse (Edit|Write). Format and auto-fix the edited Python file. Never blocks.
INPUT=$(cat)
FILE=$(printf '%s' "$INPUT" | jq -r '.tool_input.file_path // empty')
# Prefer the project's virtualenv ruff (system PATH usually has none); fall back to PATH.
RUFF=ruff; [ -x "${CLAUDE_PROJECT_DIR:-.}/.venv/bin/ruff" ] && RUFF="${CLAUDE_PROJECT_DIR:-.}/.venv/bin/ruff"
case "$FILE" in
  *.py) command -v "$RUFF" >/dev/null 2>&1 && { "$RUFF" format -q "$FILE"; "$RUFF" check -q --fix "$FILE" >/dev/null 2>&1 || true; } ;;
esac
exit 0
