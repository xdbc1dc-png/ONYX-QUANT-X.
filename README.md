# ONYX QUANT-X 0.4.0 — research replacement

A paper/research-only crypto market scanner. This package does **not** place orders, connect private exchange endpoints, or claim profitability.

## Included engines
1. Momentum Hunter — EMA trend, close location and RSI confirmation.
2. Mean Reversion — Bollinger-style z-score + RSI with slow-trend context.
3. Breakout — prior 20-bar high/low breakout with volume confirmation.
4. Volatility Expansion — expanding volatility plus directional return and volume.
5. Order Book Intelligence — top-of-book depth measured in quote notional; crossed/empty books fail closed.
6. Multi-Timeframe Confirmation — separate completed 5m/15m/1h candle frames must align. This is a callable confirmation gate; it is not silently inferred from the 1m feed.
7. Capital Protection — sizing/portfolio caps and daily-loss/drawdown kill switches.
8. Cross-venue Arbitrage Diagnostic — net-edge estimate only; explicitly not an executable arbitrage engine.

Signal scores are heuristic strengths, not probabilities. ResearchEngine returns scan data and does not execute simulated or live trades. A separate portfolio simulator is required before enabling paper execution.

## Install (Termux / Linux)
```bash
pkg update -y
pkg install python -y
cd ~/storage/downloads/ONYX_QUANT_X_v0.4.0
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m onyx_quantx --venue bingx --symbols BTC/USDT,ETH/USDT
```
Public endpoints only. Do not add exchange API keys. No live trading mode exists.

## Validation status
The automated test suite covers indicator edge cases, malformed candles, book validation, ensemble disagreement, sizing bounds, kill switches and arbitrage input validation. A test pass is not evidence of a profitable strategy.

## Backtesting and operations
Use only historical OHLCV CSV data for paper research:
```bash
python -m onyx_quantx --backtest historical.csv
python -m unittest discover -s tests -v
python -m onyx_quantx.dashboard
```
The backtest reports paper-only entry, exit, cost, win-rate and drawdown data. It does not prove forward profitability or enable live trading.

## Known limitations — deliberately not hidden
- Historical backtesting is an isolated bar-by-bar research utility; it is not independent walk-forward validation.
- No executable arbitrage: no atomic two-leg order handling, depth simulation, funding/borrow, transfer costs, FX feed, latency or legging controls.
- MTF confirmation requires caller-supplied 5m/15m/1h candle sets and does not fetch them automatically.
- Order-book signal is a snapshot heuristic; it does not model queue position, cancellations, spoofing, impact or exchange-specific depth precision.
- Fees/slippage and FX must be calibrated to each account/market before research comparisons.
- Historical walk-forward backtesting and independent audit sign-off are not included in this release.
