#!/usr/bin/env bash
set -euo pipefail
exec /opt/onyx-quantx/current/.venv/bin/python -c '
import json
import os
import sys
import time
import urllib.request

if sys.argv[1:] not in ([], ["--require-stopped"]):
    raise SystemExit("usage: healthcheck.sh [--require-stopped]")

# The dashboard may bind remotely (0.0.0.0) behind DASHBOARD_TOKEN, in
# which case a bare loopback request is rejected. When a token is present
# in the environment (loaded via EnvironmentFile), send it as Bearer.
# Loopback-bound dashboards ignore the header, so this stays compatible.
port = os.getenv("DASHBOARD_PORT", "8765")
token = os.getenv("DASHBOARD_TOKEN", "")
headers = {}
if token:
    headers["Authorization"] = f"Bearer {token}"

for attempt in range(10):
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/state",
            headers=headers,
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            data = json.load(response)
        state = data.get("operating_state", {}).get("desired_state")
        if (data.get("mode") != "DEMO"
                or data.get("live_trading_enabled") is not True
                or state not in ("STOPPED", "RUNNING")
                or (sys.argv[1:] and state != "STOPPED")):
            raise SystemExit("Dashboard VST DEMO state verification failed")
        break
    except (OSError, ValueError):
        if attempt == 9:
            raise
        time.sleep(1)
' "$@"
