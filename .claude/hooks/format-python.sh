#!/usr/bin/env bash
# PostToolUse (Edit|Write). Format and auto-fix the edited Python file. Never blocks.
INPUT=$(cat)
FILE=$(printf '%s' "$INPUT" | jq -r '.tool_input.file_path // empty')
case "$FILE" in
  *.py) command -v ruff >/dev/null 2>&1 && { ruff format -q "$FILE"; ruff check -q --fix "$FILE" >/dev/null 2>&1 || true; } ;;
esac
exit 0
