#!/usr/bin/env bash
# Runs a stdlib-only operator script on the same interpreter deploy.sh selects: DEPLOY_PYTHON if
# set, else `uv run --no-project --python ">=$MIN_PYTHON" --quiet python` when uv is installed (no project
# environment is built, and uv fetches a Python only when none on the host is new enough), else the host's
# python3. Needs Python 3.10 or newer. Replaces itself with the script, so its exit code reaches the caller unchanged.
# Usage: bash scripts/operator-python.sh scripts/<name>.py [args...]
set -euo pipefail

MIN_PYTHON="3.10"

if [[ $# -eq 0 ]]; then
  echo "usage: operator-python.sh <script.py> [args...]" >&2
  exit 2
fi

if [[ -n "${DEPLOY_PYTHON:-}" ]]; then
  read -r -a PYTHON <<<"$DEPLOY_PYTHON"
elif command -v uv >/dev/null 2>&1; then
  PYTHON=(uv run --no-project --python ">=$MIN_PYTHON" --quiet python)
else
  PYTHON=(python3)
fi

if ! "${PYTHON[@]}" -c "import sys; sys.exit(sys.version_info < tuple(map(int, '$MIN_PYTHON'.split('.'))))" >/dev/null 2>&1; then
  found="$("${PYTHON[@]}" -c 'import platform; print(platform.python_version())' 2>/dev/null || true)"
  echo "operator-python: Python $MIN_PYTHON or newer is needed (${PYTHON[*]}: ${found:-not found})." >&2
  echo "Install python3 $MIN_PYTHON+ (Debian 12 and Ubuntu 22.04 ship it), or point DEPLOY_PYTHON at one." >&2
  exit 1
fi

exec "${PYTHON[@]}" "$@"
