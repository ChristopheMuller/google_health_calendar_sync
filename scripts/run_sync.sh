#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

mkdir -p logs
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
export PYTHONPATH="$REPO_DIR/src"

exec "$PYTHON_BIN" -m health_cal_sync sync "$@"
