#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
# Use the project's Python environment when available.
PYTHON="${PYTHON:-python3}"
if [[ -x .venv/bin/python && -z "${STORELIMITLESS_DEPLOY_PYTHON:-}" ]]; then PYTHON=.venv/bin/python; fi
exec "$PYTHON" scripts/internal/deploy-cloudflare.py
