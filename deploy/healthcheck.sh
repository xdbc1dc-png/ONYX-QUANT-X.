#!/usr/bin/env bash
set -euo pipefail
exec /opt/onyx-quantx/current/.venv/bin/python -c '
import json
import sys
import time
import urllib.request

if sys.argv[1:] not in ([], ["--require-stopped"]):
    raise SystemExit("usage: healthcheck.sh [--require-stopped]")
for attempt in range(10):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/api/state", timeout=2) as response:
            data = json.load(response)
        state = data.get("operating_state", {}).get("desired_state")
        if (data.get("mode") != "PAPER"
                or data.get("live_trading_enabled") is not False
                or state not in ("STOPPED", "RUNNING")
                or (sys.argv[1:] and state != "STOPPED")):
            raise SystemExit("Dashboard PAPER state verification failed")
        break
    except (OSError, ValueError):
        if attempt == 9:
            raise
        time.sleep(1)
' "$@"
