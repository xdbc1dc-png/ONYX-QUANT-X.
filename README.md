# ONYX QUANT-X

ONYX QUANT-X is a BingX USDT perpetual futures trading project. Startup defaults
to PAPER. Live mode requires explicit configuration and a fresh START after
each engine restart. The implementation is not certified for production.

The read-only demo preflight uses the BingX VST host; the live engine does not
support autonomous demo trading.

**Live entries are blocked in this revision.** The central risk gate, order
protection and recovery paths are implemented but have not completed external
demo verification. A START request in LIVE mode fails closed rather than
submitting an entry. This does not manage or close existing positions; inspect
those on BingX.

## Live safety

- Systemd loads `BINGX_API_KEY` and `BINGX_API_SECRET` for the engine from
  `/etc/onyx-quantx/credentials.env`, not from the dashboard.
- Missing or invalid credentials produce `LIVE CONFIGURED — AUTHENTICATION
  BLOCKED`; they never start a paper engine.
- START performs authenticated account, position, open-order, contract,
  market-data and readback reconciliation before autonomous execution.
- No order is submitted merely by loading credentials or starting the process.
- Order writes are not blindly retried. Ambiguous transport outcomes are
  reconciled by client order ID/exchange order ID.
- An entry is not considered final until its exchange order reaches a terminal
  state. Any remaining open quantity is cancelled and the final executed
  quantity is read back before protection is sized.
- The central futures risk gate governs live sizing and order approval,
  including margin, exposure, leverage, stale data, liquidity and drawdown.
- Live entries remain disabled by a source-level verification guard until
  authenticated demo lifecycle evidence is available.
- Protection reconciliation only trusts exactly one active stop and take-profit
  per position, with matching side, quantity and trigger direction. Filled,
  partial, stale or mismatched protection is not treated as active.
- STOP attempts to cancel identifiable entry orders before applying
  `LIVE_STOP_POSITION_POLICY`. Ambiguous orders, unconfirmed cancellation,
  remaining positions or outstanding protection after flattening cause a halt
  and require direct exchange oversight.
- Dashboard closure does not stop the engine service.

The initial trading limits are configurable and implemented as 0.5% risk per
trade, 10% maximum position, 30% aggregate exposure, 2% daily loss, 8%
drawdown, 0.1% estimated fees, 0.05% slippage and USD 5 minimum notional.

## Demo acceptance

Run the read-only VST preflight or controlled acceptance runner:

```bash
python -m onyx_quantx.bingx_acceptance \
  --output /tmp/onyx-demo-readonly.json
python -m onyx_quantx.bingx_acceptance \
  --execute --symbol BTC-USDT --quantity 0.001 \
  --output /tmp/onyx-demo-acceptance.json
```

`--execute` is accepted only with VST demo mode, demo credentials and
`DEMO_TRADING_ENABLED=true` and `LIVE_TRADING_ENABLED=false`. It requires
known contract precision, dual-side mode, a flat selected symbol, at least
USD 5 notional, and caps each order at 10% of current VST equity. It executes
long and short sequentially, reconciles actual fills, verifies exchange-side
protection, and closes only positions and protection orders created by that
run. It never targets the production host.

The report does not claim that a partial fill occurred if the exchange filled
the full quantity. Engine STOP and fresh START require a deployed engine and
remain blocked by this standalone runner. A local isolated-store restart check
is not evidence of exchange or service recovery. Consequently the runner cannot
produce full acceptance by itself.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Install credentials in `/etc/onyx-quantx/credentials.env`, owned by root with
mode `0600`. Never put credentials in source, Git, logs or command
history. Give the BingX key read permission, Professional Futures Trading
permission, and an IP whitelist when supported; do not grant withdrawal or
unnecessary transfer permissions.

See `docs/DEPLOYMENT.md` for local-only credential entry and demo preflight.

Run:

```bash
python -m onyx_quantx --venue bingx --once
python -m onyx_quantx --venue bingx --service
python -m onyx_quantx.dashboard
```

`--once` in LIVE mode authenticates and reconciles only; it does not imply
production activation. Autonomous entries require the persisted START control
and successful readiness checks.

## Dashboard

The dashboard exposes exactly START and STOP. It shows production account,
position, open-order, execution, funding/fee and engine-reconciliation state.
If live account data cannot be retrieved, account fields show unavailable
rather than simulator balances.

Bind to `127.0.0.1:8765` by default. Remote binding requires
`DASHBOARD_TOKEN` of at least 32 characters and uses bearer authentication;
provide the token separately in root-owned mode 0600
`/etc/onyx-quantx/dashboard.env`, not the BingX credentials file. Prefer an
SSH tunnel or trusted TLS reverse proxy.

## Storage and deployment

SQLite paths are additive and preserve existing account and trade history.
Set `ONYX_DB_PATH` for the production database; do not reset or move it during
ordinary upgrades. Before an upgrade, stop the service and back up the database,
WAL/SHM files, environment configuration and application release.

The systemd units in `deploy/systemd/` run the engine and dashboard as an
unprivileged user and preserve the database under `/var/lib/onyx-quantx`.
See `docs/DEPLOYMENT.md` for Ubuntu installation and rollback procedures.

Demo and production authentication and order lifecycles have not been verified.
Do not activate live trading until independent safety and exchange testing is
complete.
