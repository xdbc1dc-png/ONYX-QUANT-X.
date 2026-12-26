#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/onyx.db}"
VENV="${ONYX_VENV:-/opt/onyx-quantx/.venv}"

install -d -m 700 "$(dirname "$DB_PATH")"
"$VENV/bin/python" - "$DB_PATH" <<'PY'
import sys
from onyx_quantx.exchange_state import ExchangeStateStore

store = ExchangeStateStore(sys.argv[1])
health = store.engine_health()
if not isinstance(health, dict) or "status" not in health:
    raise SystemExit("database migration verification failed")
PY
