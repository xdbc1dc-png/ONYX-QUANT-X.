# ONYX QUANT-X final acceptance report

> **Superseded:** The production-readiness and verification claims below are
> not established. Authenticated BingX demo and production testing did not
> occur, and live execution and protection require independent validation.
> See `docs/DEPLOYMENT.md` for current credential and demo-check instructions.

**Report date:** 2026-12-26
**Current development branch:** `copilot/onyx-lifecycle-dev`
**Release target:** none
**Overall result:** **Incomplete; do not deploy for autonomous trading.**

## Summary

The engine defaults to PAPER and disarms on restart. Live entries remain
disabled by a source-level guard. Entry finalization cancels residual order
quantity and reads back final executed quantity before protection sizing.
Reconciliation accepts protection only when the currently open exchange orders
contain exactly one active stop and take-profit matching each position's side,
quantity and trigger direction. The central risk gate is integrated into the
live entry method, but the source verification guard prevents activation;
autonomous demo order execution is not enabled or externally verified.

## Acceptance classification

| Requirement | Status |
|---|---|
| Repository and implementation | IMPLEMENTED |
| Unit/integration/precision/risk/order/state tests | AUTOMATED TESTED |
| Static analysis and dependency/security checks | AUTOMATED TESTED |
| Autonomous BingX futures execution | IMPLEMENTED in code; source guard and external lifecycle block live activation |
| Central risk and capital allocation integration | IMPLEMENTED; every live signal is size- and gate-approved before submission |
| Partial-fill finalization and protection reconciliation | IMPLEMENTED and deterministic-simulator tested; exchange lifecycle not verified |
| Duplicate prevention and restart recovery | Partial; full lifecycle not verified |
| STOP/cancel/reconcile/flatten/preserve | Fail-closed paths locally tested; exchange behavior unverified |
| Dashboard and persistent controls | Present; authenticated readiness not exchange-verified |
| Ubuntu deployment and backup/restore | Documentation and scripts present; VPS deployment not performed |
| BingX demo lifecycle | NOT VERIFIED; no demo credentials or order test |
| Production exchange authentication | NOT VERIFIED |

## Verification evidence

| Check | Actual result |
|---|---|
| Full unit suite | 148 tests passed locally |
| Ruff | Passed locally |
| mypy | Passed locally |
| Bandit / dependency audit / build | Previously passed on an earlier revision; not rerun here |
| Hosted GitHub CI | `action_required`, zero jobs; no green result |
| BingX demo / production | Not run; credentials not supplied |

## External blockers

1. Obtain owner-side BingX demo credentials and permission to run a controlled order lifecycle.
2. Add and verify an isolated BingX demo execution mode; the current engine refuses demo trading.
3. Replace the source verification guard only after independent demo lifecycle evidence.
4. Resolve repository Actions approval; hosted workflow runs currently start with `action_required` and no jobs.

No live or demo order was submitted. No authenticated account was accessed, no
production deployment occurred, and no profit expectation is established.
