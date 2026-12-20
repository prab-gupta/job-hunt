#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PY_BIN=""
for cand in python3 python3.13 python3.12 python3.11; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
    PY_BIN="$cand"
    break
  fi
done

if [ -z "$PY_BIN" ]; then
  echo "Error: Python 3.11+ is required." >&2
  echo "Install Python 3.11+ (for example: brew install python@3.12) and re-run ./bootstrap.sh." >&2
  exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Error: uv is required to install runner dependencies without touching system Python." >&2
  echo "Install uv using your package manager (for example: brew install uv) or see https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi

uv sync --python "$PY_BIN" --group runner --group dev
uv run --no-sync python -m runner.bootstrap "$@"
