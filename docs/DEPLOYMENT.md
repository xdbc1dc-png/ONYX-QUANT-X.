# Safe Ubuntu VPS deployment runbook

This is a manual, operator-approved procedure. No deployment was performed as
part of this change, and this repository does not store VPS credentials.

## Installing the paper services

The sample systemd units run the engine and dashboard as the unprivileged
`onyx` user, use `/var/lib/onyx-quantx/onyx.db`, and restart after process
failure or server reboot. They do not deploy code or enable live trading.

1. Install a reviewed release under `/opt/onyx-quantx`; create the `onyx`
   system user and an isolated virtual environment; install the pinned project
   requirements and run the test suite.
2. Create `/etc/onyx-quantx/engine.env` owned by root with mode `0600`.
   Configure `TRADING_MODE=paper`, the intended paper symbols, scan interval,
   and a random `DASHBOARD_TOKEN` of at least 32 characters if remote binding
   is required. Do not place exchange credentials in this file; this release
   has no credential or private trading API support.
3. Copy `deploy/systemd/onyx-quantx-engine.service` and
   `deploy/systemd/onyx-quantx-dashboard.service` to
   `/etc/systemd/system/`, then reload systemd and enable/start both units.
4. Keep `DASHBOARD_HOST=127.0.0.1` and access the dashboard through an SSH
   tunnel where practical. Confirm the engine reports STOPPED after startup;
   use the dashboard START control only for paper operation.
5. Verify that STOP reaches STOPPED after paper positions close. During a
   market-data outage, STOP remains STOPPING until a fresh executable quote
   permits the deterministic paper close. The service remains active to finish
   shutdown and does not interpret dashboard disconnection as STOP.

The units are examples, not a production deployment authorization. Review
paths, ownership, environment, firewall, TLS, backups and rollback procedures
for the target host before installation.

## Preconditions

1. Review and merge the desired change through the repository's normal
   protected-branch process. Do not deploy an unreviewed feature branch.
2. Confirm the CI workflow is green for the exact commit to deploy.
3. Confirm you have a tested SSH access path and know the service name,
   application directory, SQLite database path and configuration location.
4. Keep `TRADING_MODE=paper`. Do not configure exchange credentials.
5. Schedule a maintenance window and ensure sufficient disk space for a full
   SQLite backup and a copy of the currently deployed application.

## Deployment and rollback

1. Stop or quiesce the service so no process is writing the database.
2. Copy the existing SQLite database to a timestamped backup outside the
   application release directory. Preserve the original database, WAL/SHM
   files as applicable, ownership and permissions; verify the backup opens.
3. Record the current application release and preserve production environment
   files separately. Never replace them with repository example/default files.
4. Stage the verified release in a new versioned application directory. Do not
   overwrite the current release in place.
5. Install dependencies in the release's isolated virtual environment, run
   the test/configuration checks, then point the service to the staged release.
   Keep the existing database path unchanged. Do not reset account data or
   trade history.
6. Restart the service and verify its process status, loopback health/dashboard
   response, paper-only mode, account equity and recent trade history.
7. If any health check fails, stop the new release, restore the previous
   application path and service configuration, restart it, and verify account
   state against the pre-deployment backup. Do not restore/replace the database
   unless the data itself is confirmed damaged and an operator approves that
   recovery.
8. Retain the backup and previous release until the new service has been
   monitored and accepted by the operator.

Database schema changes require a separate reviewed, additive, versioned
migration plan with an automatic pre-migration backup and restoration test.
This runbook does not authorize a production deployment.
