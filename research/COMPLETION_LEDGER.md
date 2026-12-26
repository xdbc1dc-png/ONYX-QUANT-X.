# ONYX QUANT-X completion ledger

**Branch:** `copilot/onyx-final-completion-ledger`
**Head:** `83b6499`
**PR:** #19
**Updated:** 2026-12-26

## Completed

- Persistent credentials and demo/production environment separation.
- Explicit DEMO/VST mode with separate activation flag.
- Live position monitor with account, PnL and protection verification.
- START refuses persistence unless exchange reconciliation and engine heartbeat are fresh and READY.
- Deployment migration and dashboard healthcheck entrypoints.
- Persistent live performance snapshots for equity, PnL, fees, funding and drawdown.
- Verified protection resizing and replacement for partial-fill quantity changes.
- Dashboard displays live performance, PnL, fees and funding from persisted snapshots.
- VST demo acceptance runner and machine-readable redacted report output.
- Reproducible install, upgrade and rollback release scripts.
- Persistent START/STOP controls and restart disarming.
- Live market, account, position and open-order reconciliation.
- Partial-fill terminal-state reconciliation and protection quantity readback.
- Central futures sizing and pre-trade risk gate.
- Strategy and risk decision persistence.
- Fill history and funding/income persistence.
- Deterministic exchange-simulator integration tests.
- Ubuntu deployment files and fail-closed STOP behavior.

## Remaining implementation

- LIVE_ENTRY_VERIFIED external approval remains blocked.
- Real BingX demo lifecycle evidence.
- Production account authentication and VPS deployment.
- Hosted CI approval and green required checks.
- VPS deployment and restore verification.

## Latest local validation

- 161 tests passed with unittest and pytest.
- Ruff passed.
- mypy passed.
- Bandit passed.
- compileall passed.
- pip-audit found no known vulnerabilities.
- Wheel build passed.

## External blockers

- No BingX credentials or owner exchange permission.
- No real demo order was submitted.
- Hosted GitHub Actions run is `action_required`.

## Exact next task

Execute the owner-side BingX VST acceptance runner with demo credentials,
then verify the VPS install/upgrade/rollback run. Hosted Actions approval and
real demo credentials remain external blockers.
