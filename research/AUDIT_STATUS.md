# ONYX QUANT-X 0.5.1 validation status

This is a code and test status record, not independent evidence that a trading
strategy is profitable.

| Area | Implemented validation | Remaining limitation |
|---|---|---|
| Portfolio sizing | Equity/cash/exposure/fee/slippage limits and daily/drawdown gates have focused unit tests | Portfolio identity remains symbol-only; no coordinated multi-venue allocator |
| Paper account | Compounding, duplicate-entry prevention, restart persistence and risk-day rollover are tested | No partial fills, market impact, funding or borrow costs |
| Market data | Quote/candle validation, stale-data rejection and retry recovery have adapter tests | Tests use mocked exchanges; no independent live-feed certification |
| Strategy ensemble | Correlated trend-family signals count as one vote; invalid scores fail | Signals remain heuristics and have no out-of-sample profitability evidence |
| Backtesting | Next-candle-open execution, stop-first same-candle resolution, costs, metrics, disjoint walk-forward folds and parameter-sensitivity reporting are tested | No automated historical-data source or independent out-of-sample strategy evidence |
| Dashboard | Remote binding requires a long bearer token; unauthorized requests are tested | Localhost is trusted; no user/session authentication or TLS termination is included |
| Database | Restart preserves the existing account and closed-trade history | No schema migration was needed or performed; production migration/back-up behavior is untested |

The prior requested 10 forward + 10 reverse reviews per engine are **not
certified complete**. Passing automated tests is not a profitability claim,
security certification or production-deployment approval.
