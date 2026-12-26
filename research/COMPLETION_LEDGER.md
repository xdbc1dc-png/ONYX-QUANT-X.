# ONYX QUANT-X completion ledger

## Release chain and scope

PR #20 is followed by #21, #22, #23, #24 and the implementation continuation
#25, based on PR #24's head `4aaa5377c063619990abbe2803e13065e9cafba9`.
This change builds on that implementation rather than replacing it. This
ledger records the deployment fixes and evidence, not final production
acceptance.

## Contabo PAPER upgrade implementation

- Stop and verify the legacy engine/dashboard, newer engine/dashboard and any
  obsolete demo-check service before backup, migration or release replacement.
  Verification includes inactive state, zero MainPID and zero systemd cgroup
  tasks. The obsolete credential-bearing demo-check unit is retired and masked.
  Install/upgrade leave engine and dashboard services disabled and stopped.
- Take and validate an SQLite online backup, including committed WAL content;
  verify integrity, expected schema and full table-row inventories. Recheck
  source equality and service states before cutover.
- Migrate a separate copy additively. Preserve the legacy database and its
  sidecars. Missing databases, changed source data or incompatible schemas
  fail closed rather than initializing a replacement.
- Create dedicated `onyx` and `onyx-dashboard` system identities with a shared
  database group. The dashboard does not load the root-owned credentials file;
  the obsolete demo-check service is stopped and masked. Both service commands
  force PAPER and disable live/demo modes.
- Engine and dashboard startup preflights reject missing, empty, corrupt, or
  unmigrated databases. The engine atomically disarms persisted state before
  process startup, and its broker constructor independently refuses to create
  service databases.
- Rollback changes source pointers only. Explicit restore requires confirmation,
  backs up the active database first, and preserves the prior database.
- Disarmed paper restart preserves positions unless a previously requested STOP
  remains pending; explicit STOP retains its flattening policy.
- `docs/DEPLOYMENT.md` describes the exact paths, safety limits, manual health
  verification and recovery caveats.

## Local verification

- 193 pytest tests passed, including 21 subtests; 193 unittest tests passed.
- Ruff, mypy, Bandit, compileall, shell syntax and `pip-audit` passed.
- Wheel built using pip's isolated PEP 517 build environment.
- A local `detect-secrets` scan of changed files reported no findings.
- `systemd-analyze verify` passed for both units in an isolated staged root.
- Deployment tests use temporary SQLite fixtures based on the v0.5 schema and
  mocked service/account commands. They are not VPS deployment evidence.
- Exchange tests use simulations; they do not establish BingX compatibility.

## Acceptance remains blocked

- No authorized VPS operation occurred. Real service startup, health,
  permissions, legacy database preservation, restore and rollback are unverified.
- No real VST authentication, orders, fills, protection, fees or PnL were
  observed. Service STOP/restart/START acceptance against VST remains open.
- Hosted Actions run `51916604337` concluded `action_required` with zero jobs;
  owner/admin Actions approval or permissions investigation is needed. No
  hosted CI success is claimed.
- Production and demo entry verification guards remain disabled. Production
  activation requires explicit owner authorization and the outstanding gates.
