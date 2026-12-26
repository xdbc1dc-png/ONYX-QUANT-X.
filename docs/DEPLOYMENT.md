# Ubuntu VPS production deployment runbook

This is an operator-controlled procedure. The repository stores no credentials
and does not deploy or activate an exchange account.

## Preflight

1. Merge the exact reviewed release through the protected branch process.
2. Run the full test suite and build, then stage it under
   `/opt/onyx-quantx/releases/<release>`.
3. Create the `onyx` system user. Preserve `/var/lib/onyx-quantx/onyx.db`.
4. Create `/etc/onyx-quantx/engine.env` owned by root and mode `0600`.
5. Set `TRADING_MODE=LIVE`, `BINGX_DEMO_MODE=false`,
   `BINGX_BASE_URL=https://open-api.bingx.com`,
   `LIVE_TRADING_ENABLED=true`, `ONYX_DB_PATH=/var/lib/onyx-quantx/onyx.db`,
   and inject credentials through this protected file or secret manager.
6. Configure the BingX key for read and Professional Futures Trading only.
   Whitelist the server IP and omit withdrawal and transfer permissions.

## Install

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now onyx-quantx-engine.service
sudo systemctl enable --now onyx-quantx-dashboard.service
sudo systemctl status onyx-quantx-engine.service onyx-quantx-dashboard.service
```

Keep `DASHBOARD_HOST=127.0.0.1`; use SSH tunneling or a trusted TLS proxy.
The service starts STOPPED and performs startup reconciliation only after
credentials are available. It never reports READY or STARTS orders before
production authentication and account/contract/risk checks succeed.

Open the dashboard and press START only after the operator has explicitly
authorized autonomous BingX execution. STOP blocks entries, cancels eligible
entry orders and follows `LIVE_STOP_POSITION_POLICY=FLATTEN` or `PRESERVE`.

## Upgrade and rollback

1. Stop the engine and dashboard.
2. Create a timestamped backup of the SQLite database and WAL/SHM files.
   Verify ownership and successful SQLite opens.
3. Preserve the current environment file and application release.
4. Stage a new application release in a separate versioned directory.
5. Install dependencies and run tests/build checks in the new virtualenv.
6. Start the dashboard and engine against the existing database path.
7. Verify account and position reconciliation and that the engine remains
   STOPPED until explicit START.

Rollback restores the previous application and environment, never the
database merely to replace application state. Only restore database files
after operator approval when database corruption is verified.
