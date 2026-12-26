#!/usr/bin/env bash
set -euo pipefail
exec /usr/bin/python3 /opt/onyx-quantx/current/deploy/database.py \
  startup /var/lib/onyx-quantx/active/onyx.db
