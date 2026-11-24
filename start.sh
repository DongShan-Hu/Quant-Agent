#!/bin/zsh
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT:$ROOT/site-packages"
export PYTHONUTF8=1
exec "$ROOT/python/bin/python3.12" -m quant_orchestrator.watch serve
