# ONYX QUANT-X

ONYX QUANT-X is a BingX-only USDT perpetual futures trading platform for
authenticated production use. Startup defaults to explicit-paper mode. Live
mode requires `TRADING_MODE=LIVE`. The default
REST target is `https://open-api.bingx.com`; demo/VST mode is never used as a
production fallback.

Paper mode remains available only through an explicit `TRADING_MODE=PAPER`
configuration for research and testing.

## Live safety

- Credentials come only from `BINGX_API_KEY` and `BINGX_API_SECRET`.
- Missing or invalid credentials produce `LIVE CONFIGURED — AUTHENTICATION
  BLOCKED`; they never start a paper engine.
- START performs authenticated account, position, open-order, contract,
  market-data and readback reconciliation before autonomous execution.
- No order is submitted merely by loading credentials or starting the process.
- Order writes are not blindly retried. Ambiguous transport outcomes are
  reconciled by client order ID/exchange order ID.
- Entry orders use the central risk engine and verified quantity precision.
- Live entries install exchange-side stop-loss and take-profit reduce-only
  protective orders. If either cannot be confirmed, the persistent emergency
  halt prevents new entries.
- STOP blocks entries, cancels outstanding entry orders, and either flattens
  positions or preserves them according to `LIVE_STOP_POSITION_POLICY`.
- Dashboard closure does not stop the engine service.

The initial trading limits are configurable and implemented as 0.5% risk per
trade, 10% maximum position, 30% aggregate exposure, 2% daily loss, 8%
drawdown, 0.1% estimated fees, 0.05% slippage and USD 5 minimum notional.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Install credentials through a root-owned environment file or secret manager,
with mode `0600`. Never put credentials in source, Git, logs or command
history. Give the BingX key read permission, Professional Futures Trading
permission, and an IP whitelist when supported; do not grant withdrawal or
unnecessary transfer permissions.

Copy `.env.example` to the protected server environment location and set
the credential values without committing it.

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
prefer an SSH tunnel or trusted TLS reverse proxy.

## Storage and deployment

SQLite paths are additive and preserve existing account and trade history.
Set `ONYX_DB_PATH` for the production database; do not reset or move it during
ordinary upgrades. Before an upgrade, stop the service and back up the database,
WAL/SHM files, environment configuration and application release.

The systemd units in `deploy/systemd/` run the engine and dashboard as an
unprivileged user and preserve the database under `/var/lib/onyx-quantx`.
See `docs/DEPLOYMENT.md` for Ubuntu installation and rollback procedures.

Production activation is not claimed until credentials authenticate, account
and market data are read, and a real protected order acknowledgement is
observed. Without server credentials or external network access, the remaining
external action is secure credential injection and operator START.
