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
python -m onyx_quantx --venue bingx --symbols BTC/USDT,ETH/USDT --once
```

The scanner supports the public `coinbase` and `bingx` CCXT adapters. It
currently runs one venue per engine instance; do not run multiple engine
instances against one database as a substitute for a coordinated multi-venue
allocator.

Configuration is environment-based: `TRADING_MODE` must be `paper`,
`PAPER_START_USD` defaults to `100`, `PAPER_DB_PATH` selects the SQLite file,
`SYMBOLS` selects markets, and scan interval/cooldown values are configurable.
There are no API-key settings.

## Dashboard

Run `python -m onyx_quantx.dashboard`. It binds to `127.0.0.1:8765` by default.
The read-only dashboard reports equity, cash, P&L, exposure, drawdown, daily
loss, closed-trade statistics and strategy performance. Engine or market-data
health is not inferred from a separate dashboard process.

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

- The scanner is configured for one venue per engine instance and the current
  position key is a symbol, not an exchange-symbol pair. A coordinated
  multi-exchange allocator and venue-aware position identity are not yet
  implemented.
- There is no automated historical-data downloader or independent
  out-of-sample strategy evidence; backtest utilities require caller-supplied
  historical candles and reproducible callbacks.
- The paper simulator does not model partial fills, queue priority, market
  impact, funding, borrow costs or exchange-specific precision/minimums.
- Live credential management, authenticated exchange sessions, a live
  execution gateway, persisted exchange order lifecycle and reconciliation
  are not implemented. Live trading is unavailable and must remain disabled.
- The dashboard is local-first; remote requests require a bearer token and it
  is not deployed through GitHub Pages or intended to serve production account
  details publicly.
- The VPS deployment is documented as an operator-approved manual procedure;
  this repository does not contain VPS credentials or deploy automatically.

Paper results are simulations, not investment advice or claims of expected
performance.
