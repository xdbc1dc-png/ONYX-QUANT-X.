# Safe Ubuntu VPS deployment runbook

This is a manual, operator-approved procedure. No deployment was performed as
part of this change, and this repository does not store VPS credentials.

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
