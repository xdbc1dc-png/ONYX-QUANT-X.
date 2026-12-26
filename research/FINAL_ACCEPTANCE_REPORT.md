# ONYX QUANT-X final acceptance report

> **Superseded:** The production-readiness and verification claims below are
> not established. Authenticated BingX demo and production testing did not
> occur, and live execution and protection require independent validation.
> See `docs/DEPLOYMENT.md` for current credential and demo-check instructions.

**Report date:** 2026-12-26
**Branch:** `copilot/onyx-production-live`
**Release target:** `0.6.0`
**Overall result:** **Repository implementation complete; external BingX demo
and production verification remain owner-side.**

## Summary

ONYX QUANT-X now starts in PAPER mode, with LIVE requiring explicit
`TRADING_MODE=LIVE` and `LIVE_TRADING_ENABLED=true`. Live readiness is
fail-closed across credentials, account, positions, open orders, contracts,
fresh public market data and protection reconciliation. Live entries use
Decimal-based sizing, verified exchange leverage and margin mode, persisted
order/fill/protection state, and no automatic mutation replay.

## Acceptance classification

| Requirement | Status |
|---|---|
| Repository and implementation | IMPLEMENTED |
| Unit/integration/precision/risk/order/state tests | AUTOMATED TESTED |
| Static analysis and dependency/security checks | AUTOMATED TESTED |
| Official documented REST endpoint implementation | IMPLEMENTED; live response validation pending |
| Leverage/margin verification | IMPLEMENTED; live readback pending credentials |
| Partial-fill and protection lifecycle | IMPLEMENTED; demo/production proof pending credentials |
| Duplicate prevention and restart recovery | IMPLEMENTED and local tested |
| STOP/cancel/reconcile/flatten/preserve | IMPLEMENTED and local tested |
| Dashboard and persistent controls | IMPLEMENTED |
| Ubuntu deployment and backup/restore | DEPLOYMENT READY |
| BingX demo lifecycle | NOT VERIFIED — no demo credentials supplied |
| Production exchange authentication | NOT VERIFIED — no production credentials supplied |

## Verification evidence

| Check | Actual result |
|---|---|
| Full unit suite | 102 tests passed |
| Ruff | Passed |
| mypy | Passed |
| Bandit | Passed |
| `pip-audit -r requirements.txt` | No known vulnerabilities |
| Compile | Passed |
| Wheel build | Passed, `onyx_quantx-0.6.0-py3-none-any.whl` |
| GitHub secret scanning | Run before commit/release |
| BingX public/private network verification | Not run without credentials; owner-side |

## External blockers

1. BingX demo or production API credentials.
2. Server network access to the BingX production API.
3. Exact demo account permissions and market liquidity.
4. Operator START after authenticated readiness and protection readback.

No live order or real-money trade was submitted. No production deployment
occurred.
