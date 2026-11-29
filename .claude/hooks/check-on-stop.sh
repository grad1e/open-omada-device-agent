#!/usr/bin/env bash
# Stop hook: when files under src/ or tests/ have uncommitted changes, run
# scripts/check.sh. Silent when it passes. When it fails, show the end of its
# output to Claude so it can fix the problem before stopping.
set -uo pipefail

input=$(cat)

# Do not loop: if Claude is already continuing because of this hook, stop.
if [ "$(jq -r '.stop_hook_active // false' <<<"$input")" = "true" ]; then
  exit 0
fi

cd "$(jq -r '.cwd // empty' <<<"$input" || true)" 2>/dev/null || cd "$CLAUDE_PROJECT_DIR"
root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
cd "$root"

[ -n "$(git status --porcelain -- src tests)" ] || exit 0
# A branch made before scripts/check.sh existed has nothing to run.
[ -x scripts/check.sh ] || exit 0

if output=$(scripts/check.sh 2>&1); then
  exit 0
fi

{
  echo "scripts/check.sh failed. Fix it before you stop:"
  tail -n 40 <<<"$output"
} >&2
exit 2
