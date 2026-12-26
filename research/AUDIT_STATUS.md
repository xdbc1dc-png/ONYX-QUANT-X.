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
| Operating controls | START/STOP desired state, same-origin API controls, service restart persistence and executable-quote paper flattening are tested | No live exchange-position reconciliation; dashboard/API is not a multi-user control plane |
| Service supervision | systemd engine and dashboard unit examples use restart-on-failure and boot enablement | Units have not been installed on or tested against a production host |

The prior requested 10 forward + 10 reverse reviews per engine are **not
certified complete**. Passing automated tests is not a profitability claim,
security certification or production-deployment approval.

This repository still has no perpetual-futures execution, leverage/margin or
liquidation model, funding accounting, dynamic contract discovery, multi-venue
allocator, live credential manager, or live order gateway. Coinbase/BingX
perpetual product and account eligibility have not been verified. Live trading
remains unavailable.
