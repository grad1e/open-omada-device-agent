#!/usr/bin/env bash
# Run every check a commit must pass: lint, tests and shell syntax.
# Exits non-zero if any check fails. Run it from anywhere in the checkout.
set -uo pipefail

cd "$(dirname "$0")/.."

# Use the project's virtual environment when there is one. In a git
# worktree, fall back to the main checkout's .venv.
main_venv="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/../.venv"
if [ -n "${PYTHON:-}" ]; then
  py=$PYTHON
elif [ -x .venv/bin/python ]; then
  py=.venv/bin/python
elif [ -x "$main_venv/bin/python" ]; then
  py=$main_venv/bin/python
else
  py=$(command -v python3 || command -v python)
fi

failed=()

run() {
  local name=$1
  shift
  echo "==> $name"
  if ! "$@"; then
    failed+=("$name")
  fi
}

run "ruff" "$py" -m ruff check .
run "pytest" "$py" -m pytest -q
for script in scripts/*.sh; do
  run "bash -n $script" bash -n "$script"
done
# Scripts that run on the AP use BusyBox ash, so check them as POSIX sh.
for script in scripts/openwrt/*; do
  run "sh -n $script" sh -n "$script"
done

if [ ${#failed[@]} -gt 0 ]; then
  echo "FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "All checks passed."
