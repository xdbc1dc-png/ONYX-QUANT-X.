# ONYX QUANT-X completion ledger

**Branch:** `copilot/onyx-live-protection-final`
**Latest implementation PR:** #23
**Ledger PR chain:** #20 -> #21 -> #22 -> #23
**Implementation PR:** #21 (dependent on #20)
**Parent PR #20 head:** `4eef7f48a652291137d746aa448cc1b12d6df6da`
**Updated:** 2026-12-26

## Preserved implementation

- PAPER/DEMO/LIVE configuration separation and source-level live/demo entry guards.
- Central risk checks, dynamic account-equity sizing, long/short execution path,
  fill reconciliation, exchange protection lifecycle, and persistent STOP controls.
- Dashboard status/performance data and restart disarming.
- Release install, upgrade, rollback, migration, health-check, and backup scripts.
- Existing test coverage and CI workflow.

## Demo acceptance runner strengthened in this change

- Read-only remains the default. Execute mode requires the official VST host,
  `BINGX_DEMO_MODE=true`, `DEMO_TRADING_ENABLED=true`, and
  `LIVE_TRADING_ENABLED=false`.
- Requires known contract quantity/price precision, dual-side mode, a flat
  selected symbol, explicit quantity, exchange minimums, and enough current VST
  equity/margin. It reads BingX contract specs, trading rules, and leverage
  capacity before order writes. Per-order notional is capped at 10% of current
  VST equity. Exchange request and position-accounting fields follow BingX's
  published API reference; VST's shared production permissions are documented.
- Runs long and short sequentially, verifies exchange fills, sizes protection
  to confirmed position quantity, verifies active protection readback, closes
  only positions it opened, and cancels only its own protection orders.
- It now requires account-wide flatness, API entry/close availability, and
  reports per-side and emergency-close evidence without touching unrelated
  account state.
- Live hedge-mode protection submits without `reduceOnly`; one-way mode submits
  with `reduceOnly=true`. Entry completion now requires exact exchange position
  and active stop/take-profit readback before reporting protected=true.
- Does not invent partial fills. Reports the lifecycle as partial when an
  exchange or deployed-service step is not actually observed.
- The local restart-state check is isolated and is not represented as a real
  process restart or exchange acceptance.
- The release installer no longer uses destructive `rsync --delete`; migrations
  run as the service account. It installs/enables both systemd units without
  starting them. Upgrades verify a database backup, database integrity
  before/after migration, and both systemd service states.

## Latest local validation

- 169 unittest tests passed, including 19 subtests.
- 169 pytest tests passed, including 19 subtests.
- Ruff passed.
- Mypy passed.
- Bandit passed.
- Compileall and shell syntax checks passed.
- pip-audit reported no known vulnerabilities.
- Wheel build passed.
- Runner lifecycle is covered by deterministic mocked-exchange tests; these are
  not BingX evidence.
- Deployment script behavior is still not exercised on an Ubuntu VPS.

## Still not accepted / external blockers

- No BingX VST credentials or account permission were available; no real demo
  authentication, fill, protection, fee, or PnL evidence was obtained.
- Deployed-engine STOP, fresh START, and real process-restart recovery have not
  been exercised by the standalone runner.
- Production account authentication, VPS deployment, database preservation,
  restore, rollback, and service health remain unverified.
- GitHub Actions run `51914140893` is `action_required` with zero jobs. Approval
  or repository Actions settings access is required; the session previously
  received permission-denied responses and must not bypass repository policy.
- `LIVE_ENTRY_VERIFIED` and `DEMO_ENTRY_VERIFIED` remain false. Production
  activation remains disabled.

## Continuation

PR #20 remains open as a draft against `main`; repository rules blocked direct
updates to protected heads, so the implementation is maintained in the ordered
draft chain PR #20 -> PR #21 -> PR #22 -> PR #23.
Run the owner-controlled VST runner only with demo credentials and a dedicated
flat demo symbol/account. Then verify engine STOP/restart/START and deployment
on the target Ubuntu host. Do not mark the project accepted or enable live
entries until those external checks and hosted CI are complete.
