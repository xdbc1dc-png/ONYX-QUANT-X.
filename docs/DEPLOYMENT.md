# Ubuntu 24.04 deployment

This procedure is for the existing PAPER installation, not a fresh database.
It has automated fixture coverage, but **has not been executed on the Contabo
VPS**. Do not treat it as deployment acceptance. Obtain an authorized maintenance
window and inspect the release and rollback compatibility before use.

The known legacy services are `onyx-quantx.service` and
`onyx-dashboard.service`; the known database is
`/opt/onyx-quantx/ONYX_QUANT_X_v0.5.0/data/onyx.db`. Its WAL and SHM files
may contain current state. Never copy the database file alone or delete its
sidecars. Do not run these commands against production without authorization.

## Credentials and safety

Preserve `/etc/onyx-quantx/credentials.env` in place, owned by root, mode 0600.
The installer checks metadata only; it does not display, copy, or edit the
file. The engine's systemd unit is the only service that loads it; the
dashboard uses a separate `onyx-dashboard` Unix identity, loads only
`/etc/onyx-quantx/dashboard.env` and unsets BingX credentials. Store only
`DASHBOARD_TOKEN` in that root-owned mode 0600 file; do not put exchange keys
there. The two identities share the `onyx` group
solely to access the shared database, its WAL and SHM. Restrict group membership.
The obsolete standalone demo-check service is stopped and masked during
upgrade. Environment variables remain visible to privileged processes. Never
enter credentials in shell commands, logs, source control, or support requests.
For an existing deployment with the dashboard token in `credentials.env`,
securely place that token in `dashboard.env` before starting the updated
dashboard; do not move or expose the BingX credentials. A remotely bound
dashboard refuses to start without a valid dashboard token.

The installed engine and dashboard force `TRADING_MODE=DEMO`,
`LIVE_TRADING_ENABLED=false`, `DEMO_TRADING_ENABLED=true`, and
`BINGX_DEMO_MODE=true` at process launch. Installation and migration do not
start the services. The engine disarms on restart; an explicit fresh START is
needed. The services are installed **disabled and stopped**.

For the exchange engine, startup first performs a read-only server-time and
account probe. Temporary failures receive up to three attempts with bounded
backoff; rate-limit cooldowns are respected. Exhausted transient failures exit
with status 75 so systemd can restart the process. Authentication or
reconciliation failures that need investigation exit with status 78; the
provided unit does not automatically restart that exit. Reconciliation may
manage protection, so it is never blindly replayed by the startup retry loop.
Diagnostic events contain the request method, endpoint, HTTP and BingX codes,
sanitized exchange message, phase and time-sync status, but never signed URLs.

The checked-in PAPER unit remains PAPER-only. The upgrade script installs
`onyx-quantx-engine-demo.service` AS `onyx-quantx-engine.service` for the
VST demo deployment, preserving these restart settings and explicitly
enforcing DEMO mode with live trading disabled; it verifies the DEMO unit
against the staged release before installing. Do not overwrite an existing
unit or VPS source changes without reviewing them. On restart a fresh
START is still required; demo entry remains disabled until its exchange
lifecycle is independently verified.

## Upgrade

Provision Git, curl, Python 3, its venv support and pip using the host's package
manager. Stage a trusted checkout of the exact reviewed release separately from
the legacy application. Run its script as root:

```bash
sudo ./deploy/upgrade-release.sh <reviewed-tag-or-commit> <repository-url>
```

`install-release.sh` uses the same procedure and intentionally refuses to
initialize a missing database. The script stops and verifies the legacy and
new service names, plus any obsolete demo-check service, before touching state.
Verification requires each unit to be inactive with MainPID zero and no
remaining cgroup tasks; a systemd `[not set]` TasksCurrent (no cgroup
accounting) is accepted only together with inactive + MainPID 0. Services
active before deployment are recorded and restarted if deployment aborts;
a successful deployment still leaves services stopped and disabled. It
creates a SQLite online
backup, checks integrity, expected schema and complete row inventories, then
creates and validates dedicated `onyx` and `onyx-dashboard` system users and
the `onyx` group. It fetches the
specified release, verifies its deployment scripts match the executing
checkout (including the DEMO engine unit), builds its own virtualenv, and
migrates a *separate copy* of the
verified backup. Existing tables and records must remain unchanged. Before
activation, it rechecks the services and compares the source with the backup.
The legacy database and its sidecars are not overwritten or chowned.

When a service is deliberately started later, its preflight refuses a missing,
empty, corrupt, or unmigrated active database. The engine preflight atomically
sets the persisted desired state to STOPPED before the application process
starts, retaining a pending STOPPING state. The application constructors also
refuse to initialize a database when running under the release service units.
The dashboard performs a read-only schema and integrity check.

Backups are stored under `/var/backups/onyx-quantx/`. New releases are under
`/opt/onyx-quantx/releases/`, with `/opt/onyx-quantx/current` and
`previous` pointing to source directories. The migrated database lives under
`/var/lib/onyx-quantx/databases/`, selected by
`/var/lib/onyx-quantx/active/onyx.db`. The script leaves services stopped;
failure also requires inspection before further action. A power loss between
pointer updates can leave inconsistent release/database pointers: inspect both
and their compatibility while services remain stopped before recovery. The
scripts roll back pointers after detected command failures, but cannot make
multiple filesystem pointer renames atomic across sudden power loss.
`ONYX_*` path overrides in scripts are for isolated test fixtures, not a
supported production relocation; the installed units use the fixed paths above.

After review, an authorized administrator may start the engine, then dashboard,
without issuing START:

```bash
sudo systemctl start onyx-quantx-engine.service
sudo systemctl start onyx-quantx-dashboard.service
sudo systemctl is-active onyx-quantx-engine.service onyx-quantx-dashboard.service
sudo journalctl -u onyx-quantx-engine.service -u onyx-quantx-dashboard.service --since '-5 minutes' --no-pager
```

The dashboard unit runs its authenticated healthcheck during startup using
the token from `dashboard.env`. `systemctl`
checks service activity, not the correctness or freshness of account data.
Inspect dashboard engine heartbeat and retained account/position/trade history
separately. Restrict dashboard access and use an authenticated HTTPS reverse
proxy. The healthcheck's optional `--require-stopped` is for initial
verification; the unit's normal readiness check permits RUNNING.

## Backup, rollback, and explicit restore

Back up with `sudo /opt/onyx-quantx/current/deploy/backup.sh`; the SQLite online
backup includes committed WAL contents and verifies integrity and all table
records. Store backups securely and test recovery separately. Credentials are
never included.

`sudo /opt/onyx-quantx/current/deploy/rollback-release.sh` stops and verifies
services, then swaps application pointers only. It never restores, replaces,
or resets a database. The old v0.5 service units and application may use the
original database path rather than the migrated active database: **do not start
them until paths, unit files and schema compatibility are reviewed**.

Restoring data is a separate, destructive-in-effect operator decision:

```bash
sudo /opt/onyx-quantx/current/deploy/restore.sh --confirm-restore <verified-backup.db>
```

This stops services, backs up the active database first, snapshots the selected
backup into a new directory, switches the active pointer, retains the previous
database, and leaves services stopped. Verify the selected backup, time, records,
and release/schema compatibility before resuming; later records will not be
present in the restored active copy. No automated test substitutes for a real
VPS recovery exercise.

## BingX demo acceptance

No actual VST lifecycle has been verified. The standalone
`python -m onyx_quantx.bingx_acceptance` runner is read-only by default;
`--execute` is an explicit demo-order operation requiring VST configuration,
demo credentials and an explicit quantity. Use only a separately authorized,
dedicated flat demo account, never the deployed PAPER service's environment.
It rejects production endpoints and tracks its own orders and positions.
Partial fills are reported only if observed. Its local restart check is not a
deployed service STOP/restart/START test. Machine-readable evidence must be
reviewed before any claim of exchange acceptance. LIVE and DEMO entry guards
remain disabled pending separate verification and owner authorization.
