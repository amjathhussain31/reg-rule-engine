#!/usr/bin/env bash
# SessionStart. Print branch, uncommitted work and the current task so every session starts oriented.
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
echo "== Session context =="
if git rev-parse --git-dir >/dev/null 2>&1; then
  echo "Branch: $(git branch --show-current 2>/dev/null)"
  echo "Uncommitted:"; git status --short 2>/dev/null | head -15
  echo "Last commits:"; git log --oneline -5 2>/dev/null
fi
if [ -f docs/PROGRESS.md ]; then
  echo "Current task (docs/PROGRESS.md):"
  grep -m1 -A6 '^## Now' docs/PROGRESS.md 2>/dev/null
fi
exit 0
