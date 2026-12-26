# ONYX QUANT-X completion ledger

**Branch:** `copilot/onyx-performance`
**Head:** `294073c`
**PR:** #14
**Updated:** 2026-12-26

## Completed

- Persistent credentials and demo/production environment separation.
- Explicit DEMO/VST mode with separate activation flag.
- Live position monitor with account, PnL and protection verification.
- START refuses persistence unless exchange reconciliation and engine heartbeat are fresh and READY.
- Deployment migration and dashboard healthcheck entrypoints.
- Persistent live performance snapshots for equity, PnL, fees, funding and drawdown.
- Persistent START/STOP controls and restart disarming.
- Live market, account, position and open-order reconciliation.
- Partial-fill terminal-state reconciliation and protection quantity readback.
- Central futures sizing and pre-trade risk gate.
- Strategy and risk decision persistence.
- Fill history and funding/income persistence.
- Deterministic exchange-simulator integration tests.
- Ubuntu deployment files and fail-closed STOP behavior.

## Remaining implementation

- Continuous protection adjustment after partial fills.
- LIVE_ENTRY_VERIFIED external approval remains blocked.
- Real BingX demo and production lifecycle evidence.
- Hosted CI approval and green required checks.
- VPS deployment and restore verification.

## Latest local validation

- 155 tests passed.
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

Implement partial-fill protection adjustment and verify the remaining STOP,
restart, fee/funding and dashboard acceptance paths. Complete owner-independent
tasks first; real exchange verification remains externally blocked.
