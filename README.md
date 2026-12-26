# ONYX QUANT-X

ONYX QUANT-X is a **paper-trading and research** application. Live order
submission is not implemented. Exchange access uses public market-data
endpoints only, and the broker is a local SQLite simulator.

## Safety and portfolio rules

- New databases begin with USD 100. Existing account rows and trade history
  are preserved when the application restarts; changing `PAPER_START_USD`
  does not reset an existing account.
- Position sizes are recalculated from current equity, cash, existing exposure,
  stop distance, fees and slippage. Profits remain in the account and compound.
- Central risk defaults are 0.5% equity risk per trade, 10% maximum position,
  30% total gross exposure, 2% daily loss, 8% peak drawdown, 0.1% fees,
  0.05% slippage and USD 5 minimum notional.
- Strategies only produce signals. Risk approval and sizing happen in
  `PaperBroker`; strategies cannot submit orders.
- SQLite persistence is additive (`CREATE TABLE IF NOT EXISTS`); no destructive
  database reset or migration is performed.

## Install and run

Python 3.11–3.13:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m onyx_quantx --venue bingx --once
```

The adapter is BingX-only and sets CCXT's market type to `swap`. With no
`SYMBOLS` allowlist, the scanner discovers active linear USDT-settled
perpetuals from exchange metadata and ranks ticker data by 24-hour quote
volume and absolute price change, subject to volume and spread filters. This
public market-data implementation does not establish private account
eligibility or verify live derivatives execution. `SYMBOLS` can optionally
restrict the scan.

Configuration is environment-based: `TRADING_MODE` must be `paper`,
`PAPER_START_USD` defaults to `100`, `PAPER_DB_PATH` selects the SQLite file,
`SYMBOLS` optionally allowlists markets, and scan interval/cooldown values are
configurable. There are no API-key settings.

## Dashboard

Run the engine service with `python -m onyx_quantx --service` and the dashboard
with `python -m onyx_quantx.dashboard`. The service starts in the persisted
STOPPED state. The dashboard binds to `127.0.0.1:8765` by default and exposes
exactly two operational controls: START and STOP. START persists RUNNING; the
engine resumes after process/server restart and continues independently of the
browser. STOP persists STOPPED, blocks new entries, and closes paper positions
at fresh executable bid/ask quotes. If fresh quotes are unavailable, the
service remains STOPPING and retries rather than fabricating a close.

The dashboard displays paper account state and strategy statistics. The engine
persists a heartbeat and scan health in SQLite; a running heartbeat older than
180 seconds is displayed as stale. Engine and market-data status are separate.
The exchange indicator reports public BingX market data only, not authenticated
exchange connectivity.

Remote binding is disabled unless `DASHBOARD_HOST` is explicitly configured
and `DASHBOARD_TOKEN` is at least 32 characters. Remote HTTP requests require
`Authorization: Bearer <token>`. Prefer an SSH tunnel rather than exposing the
dashboard to the public internet.

## Backtesting

`onyx_quantx.backtest.backtest(candles, signal_fn, ...)` accepts chronologically
ordered OHLCV candles and a callback that returns a `BacktestSignal` from the
history it receives. A signal at a candle close can fill no earlier than the
next candle open. The simulator includes configured fees and slippage, exits
on stop/target, assumes the stop is hit first when both levels are touched in
one candle, and closes a remaining position at the end of the input.

The report includes net profit/return, benchmark return, win rate, profit
factor, expectancy, average win/loss, maximum drawdown, Sharpe/Sortino,
trade count and fee/slippage totals. `walk_forward` fits a supplied strategy
factory on expanding prior-only training windows, provides each test fold with
its legitimate preceding feature history, evaluates disjoint future folds and
compounds between them. A signal formed at the training boundary can fill only
at the first test candle's open. `parameter_sensitivity` reports every
provided parameter set without selecting a presumed winner. These tools do
not themselves constitute independent market validation or evidence of
profitability; no strategy is represented as profitable.

## Development and CI

GitHub Actions runs the test suite on Python 3.11, 3.12 and 3.13, validates
paper configuration, compiles the package, builds a wheel, runs dependency
review on pull requests and CodeQL analysis.

## Known limitations

- The current position key is a symbol, not an exchange instrument identifier.
  A coordinated portfolio allocator and instrument-level risk controls are
  not implemented.
- There is no automated historical-data downloader or independent
  out-of-sample strategy evidence; backtest utilities require caller-supplied
  historical candles and reproducible callbacks.
- The paper simulator does not model perpetual contracts, leverage, margin,
  liquidation, partial fills, queue priority, market impact, funding, borrow
  costs or exchange-specific precision/minimums.
- Market discovery and simple liquidity ranking use public BingX swap metadata
  and tickers, but do not include funding/open-interest analysis,
  exchange-verified profitability estimates or full market-regime ranking.
- Authenticated BingX access and a live execution gateway are fail-closed
  implementations behind `LIVE_TRADING_ENABLED=false` and
  `BINGX_DEMO_MODE=true`; credentials are read only from process environment
  variables and are never persisted or returned by dashboard APIs. Official
  BingX demo endpoint and response verification remains an external blocker.
- Futures margin/liquidation calculations and persistent exchange order-state
  types are implemented for independently testable accounting. They are not
  evidence that BingX contract rules or private endpoints are verified.
- The dashboard is local-first; remote requests require a bearer token,
  same-origin control requests, and should be exposed only through an SSH
  tunnel or trusted TLS reverse proxy.
- systemd unit examples are provided, but deployment remains a separate,
  operator-approved manual procedure. No VPS credentials are stored and no
  deployment workflow is configured.

Paper results are simulations, not investment advice or claims of expected
performance.
