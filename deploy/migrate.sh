#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 2 ]]; then
  echo "usage: $0 <verified-source-backup> <new-database-path>" >&2
  exit 2
fi
VENV="${ONYX_VENV:-/opt/onyx-quantx/current/.venv}"
exec "$VENV/bin/python" "$(dirname "$0")/database.py" migrate "$1" "$2"
