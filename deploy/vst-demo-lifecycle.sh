#!/usr/bin/env bash
set -euo pipefail

CREDENTIALS_FILE="${CREDENTIALS_FILE:-/etc/onyx-quantx/credentials.env}"
if [[ ! -r "$CREDENTIALS_FILE" ]]; then
  echo "credentials file is unavailable" >&2
  exit 78
fi
# shellcheck disable=SC1090
set -a
source "$CREDENTIALS_FILE"
set +a
export TRADING_MODE="DEMO"
export LIVE_TRADING_ENABLED="false"
export BINGX_DEMO_MODE="true"
export DEMO_TRADING_ENABLED="true"
export BINGX_BASE_URL="https://open-api-vst.bingx.com"

RELEASE_ROOT="$(cd -- "$(dirname -- "$0")/.." && pwd)"
export PYTHONPATH="$RELEASE_ROOT${PYTHONPATH:+:$PYTHONPATH}"
PYTHON_BIN="${PYTHON_BIN:-$RELEASE_ROOT/.venv/bin/python}"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN=python3
exec "$PYTHON_BIN" -m vst_demo_lifecycle "$@"
