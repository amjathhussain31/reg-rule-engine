#!/usr/bin/env bash
# Stop hook. If Python changed this turn (vs HEAD), run the fast suite; on failure, send Claude back to fix it.
INPUT=$(cat)
[ "$(printf '%s' "$INPUT" | jq -r '.stop_hook_active // false')" = "true" ] && exit 0
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
git rev-parse --git-dir >/dev/null 2>&1 || exit 0
CHANGED=$( { git diff --name-only HEAD 2>/dev/null; git ls-files --others --exclude-standard; } | grep -E '\.py$' || true)
[ -z "$CHANGED" ] && exit 0
TO=""; command -v timeout >/dev/null 2>&1 && TO="timeout 300"   # macOS has no timeout by default
if ! OUT=$($TO python3 -m pytest -m "not slow" -q -x -p no:warnings 2>&1); then
  printf 'make test-fast is failing after your Python changes. Fix it before stopping, or tell the owner exactly why it cannot pass.\n%s\n' "$(printf '%s' "$OUT" | tail -25)" >&2
  exit 2
fi
if command -v ruff >/dev/null 2>&1 && ! LINT=$(ruff check . 2>&1); then
  printf 'ruff check is failing:\n%s\n' "$(printf '%s' "$LINT" | tail -15)" >&2
  exit 2
fi
exit 0
