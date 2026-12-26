#!/usr/bin/env bash
set -euo pipefail

HOST="${DASHBOARD_HOST:-127.0.0.1}"
PORT="${DASHBOARD_PORT:-8765}"
if [[ -n "${DASHBOARD_TOKEN:-}" ]]; then
  curl --fail --silent --show-error --max-time 5 \
    -H "Authorization: Bearer ${DASHBOARD_TOKEN}" \
    "http://${HOST}:${PORT}/api/state" >/dev/null
else
  curl --fail --silent --show-error --max-time 5 \
    "http://${HOST}:${PORT}/api/state" >/dev/null
fi
