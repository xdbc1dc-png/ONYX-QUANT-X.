# ONYX QUANT-X engineering acceptance audit

**Audit date:** 2026-12-26  
**Branch:** `feat/onyx-autonomous-platform`  
**Audited starting HEAD:** `d0fd79915907a6cf3e2da67bac3d6d6f5e27d9f6` (audit fixes below are in the report's change set)  
**Target:** BingX USDT-margined perpetual futures  
**Conclusion:** **Not accepted as an autonomous live perpetual-futures platform.** This branch contains a paper simulator, a BingX public-data adapter, basic metadata/ticker market discovery, a read-only dashboard with paper controls, and research backtesting. No private account endpoint, live order path, leverage/margin engine, funding ledger, or exchange reconciliation exists.

This audit inspects the feature branch source, not only its file list. “Tested” means the named test or command ran locally; mock tests do not verify BingX. No live credentials or orders were used.

## Repository inventory

| Path/component | Purpose, inputs and outputs | Callers/dependencies | Current status |
|---|---|---|---|
| `onyx_quantx/__init__.py` | Package version `0.5.1` | Package metadata | Version marker only |
| `onyx_quantx/__main__.py` | CLI for BingX public scan, one-shot or service loop, and a CSV momentum backtest | `engine`, `backtest`, `strategies`, pandas | Paper/research CLI; no live mode |
| `onyx_quantx/config.py` | Reads paper mode, starting cash, optional symbol allowlist, SQLite path, scan interval and cooldown from environment | Imported by CLI, engine and dashboard | Rejects non-paper mode; no live configuration |
| `onyx_quantx/indicators.py` | OHLCV validation, EMA, RSI, ATR and feature columns | Called by strategy functions | Implemented research indicators; not contract- or funding-aware |
| `onyx_quantx/strategies.py` | Momentum, mean reversion, breakout, volatility expansion, MTF trend, order-book imbalance, ensemble and an arbitrage diagnostic | Called by `engine`; indicator dependency | Heuristic signals; arbitrage diagnostic is not called by the engine and is cross-venue/spot-oriented |
| `onyx_quantx/risk.py` | `RiskLimits` and equity/stop/cost-based notional sizing | Called by paper broker and backtest | Spot-style cash/exposure guardrails; no leverage or margin |
| `onyx_quantx/exchanges.py` | CCXT BingX client, swap metadata filtering, ticker ranking, ticker/book/OHLCV snapshot validation and network retry | Called by paper engine | Public data only; no auth/order APIs |
| `onyx_quantx/engine.py` | Builds closed-candle frames, calls strategies and ensemble, sends approved paper intents to broker, runs desired-state loop | CLI, systemd; uses `Venue`, `PaperBroker`, strategies, pandas | Paper-only; no exchange execution; engine error/health telemetry is incomplete |
| `onyx_quantx/paper.py` | SQLite USD paper account, simulated fills, positions, close/stop/target management, P&L, operating state and event history | Engine, dashboard, tests; `risk.py` | Immediate all-or-none simulation; not a perpetual futures ledger |
| `onyx_quantx/backtest.py` | Chronological single-position simulator, metrics, expanding walk-forward and parameter sensitivity | CLI, tests; pandas and risk functions | Spot-style simulation; no funding, margin, liquidation or portfolio of symbols |
| `onyx_quantx/dashboard.py` | HTTP static UI, `/api/state`, and `/api/control` START/STOP requests | systemd, browser; `PaperBroker` | Local unauthenticated loopback; remote bearer token; status fields for engine/feed are placeholders (`not_observed`) |
| `web/index.html` | Monitoring UI with exactly two buttons, START and STOP | Served by dashboard | Paper account fields only; no real margin/orders/funding/connectivity telemetry |
| `deploy/systemd/onyx-quantx-engine.service` | Starts/restarts the paper engine service | Operator-installed systemd unit | Example with fixed `/opt/onyx-quantx` paths; not installed/tested on a server; no systemd watchdog notification |
| `deploy/systemd/onyx-quantx-dashboard.service` | Starts/restarts dashboard independently of engine | Operator-installed systemd unit | Same deployment limitations |
| `docs/DEPLOYMENT.md` | Manual deployment, backup and rollback runbook | Operator | Not a deployment automation or VPS verification |
| `.gitignore` | Excludes environment files, key-like files, database/runtime files and build artifacts | Git | No committed secrets were found by the scans below |
| `SECURITY.md` | Paper-only and dashboard boundary | Operators | Correctly states no exchange credentials or live orders |
| `README.md` | Install, use, paper/backtest documentation and limitations | Users | Describes actual paper-only boundary |
| `research/AUDIT_STATUS.md` | Earlier audit/validation notes | Research documentation | Supplemented by this more complete audit |
| `research/ENGINEERING_ACCEPTANCE_AUDIT.md` | This component inventory, evidence, matrix and remediation report | Repository users/reviewers | Requested audit output |

### Test and CI inventory

| Path | Coverage observed |
|---|---|
| `tests/test_allocator.py` | Position sizing, compounding scale, cash and gross exposure limits, daily loss, drawdown and invalid numeric inputs |
| `tests/test_backtest.py` | Next-open fill, stop-first collision, costs, chronological splits, warmup history, walk-forward and parameter reports |
| `tests/test_config.py` | Paper-only mode, interval validation, empty allowlist/dynamic universe |
| `tests/test_core.py` | RSI edge cases, invalid OHLCV, order-book and ensemble cases, MTF, basic sizing, arbitrage diagnostic |
| `tests/test_dashboard.py` | Remote token checks and HTTP START/STOP plus cross-origin rejection |
| `tests/test_engine.py` | Closed-bar selection, freshness, gaps, duplicate/out-of-order bars and invalid OHLC bounds |
| `tests/test_exchanges.py` | Mock ticker freshness, retry, BingX-only selection, metadata filters, ticker liquidity/spread filtering, metadata refresh and spot rejection |
| `tests/test_paper.py` | Simulated P&L/compounding, duplicate symbol position, restart persistence, daily rollover, corrupt balance, durable state, paper flattening and loop state |
| `.github/workflows/ci.yml` | Python 3.11/3.12/3.13 test/compile/wheel matrix, dependency review on PR, CodeQL |

No separate portfolio allocator, authenticated exchange integration test, testnet integration test, execution/order lifecycle test, or actual multi-module strategy-to-broker exchange test exists.

The persistent worker is `PaperTradingEngine.run_forever()` in the engine
process. There is no separate task queue, scheduler framework, or worker
pool. The dashboard uses `ThreadingHTTPServer` only for HTTP requests. No
Docker, deployment workflow, migration framework or production configuration
is tracked.

## Dependency and build audit

`requirements.txt` declares open lower bounds only:

| Declared dependency | Local installed version | Use found in source |
|---|---:|---|
| `ccxt>=4.4.0` | `4.5.99` | BingX public market-data client; no private endpoint usage |
| `numpy>=1.26` | `2.5.5` | No direct import; pandas dependency functionality may use it transitively |
| `pandas>=2.2` | `3.1.2` | OHLCV frames, indicators and backtesting |
| `python-dotenv>=1.0` | `1.2.4` | No import/use found |

Python standard-library modules provide HTTP, SQLite, JSON, math, time, CLI and tests. Build backend is `setuptools>=68`; dependencies are loaded dynamically from `requirements.txt`. There is no lock/constraints file, so dependency resolution is not reproducible by version. These broad ranges do not establish compatibility for all future releases.

`pip check` reported **“No broken requirements found.”** The project installed in a fresh Python 3.12 virtual environment, built a wheel, and the wheel includes `web/index.html` under the environment’s `web/` data directory. Fresh-environment tests passed before the last audit-only candle validation/test additions; the final 59-test run was on the already-installed project venv. Python 3.11 and 3.13 were not run locally.

`pip-audit`, Bandit, Ruff and mypy were not installed. A vulnerability scan and type/lint checks therefore were not run. GitHub dependency review/CodeQL workflows exist, but the latest CI run reported `action_required` with no jobs, not a successful run. GitHub secret-scanning API returned zero alerts; GitHub code-scanning API returned 404 (`no analysis found`). No claim of vulnerability-free dependencies or CodeQL clearance is made.

## Pipeline trace

1. `engine.run_once()` asks `Venue.perpetual_symbols()` for metadata-filtered swap symbols, then ranks eligible tickers (or checks an explicit allowlist); open paper symbols are also fetched for management.
2. `Venue.snapshot()` retrieves public ticker, order book and 1-minute OHLCV. `engine._frames()` separately fetches 5-minute, 15-minute and 1-hour OHLCV.
3. `candle_frame()` discards forming bars and now rejects malformed, out-of-order, duplicate, gapped and stale candle sequences. Indicators use only the resulting closed candles.
4. Strategy functions produce heuristic `Signal`s. `ensemble()` collapses its trend-family signals to one vote and requires independent directional families.
5. `engine` checks entry signal, positive stop distance, cooldown and persisted service state, then calls `PaperBroker.open_position()`.
6. `PaperBroker` runs equity/cash/exposure/daily-loss/drawdown sizing in a SQLite transaction and simulates an immediate fill. This is not a leveraged futures allocator.
7. `PaperBroker.manage_positions()` updates paper marks and closes simulated positions at stop/target. The dashboard reads the local paper DB and updates operating state only.
8. There is **no pipeline edge** from the strategy/broker to an authenticated BingX endpoint. Orders, exchange positions, exchange balances, funding and execution events are not represented.

## Acceptance matrix

Statuses describe the requested BingX perpetual-futures system, not whether a similarly named file exists.

| Component | Implemented | Integrated | Tested | Verified |
|---|---|---|---|---|
| Package install/build | PASS | PASS | PASS | PASS |
| BingX public CCXT adapter | PARTIAL | PARTIAL | PASS | BLOCKED |
| Active linear USDT contract discovery | PARTIAL | PARTIAL | PASS | BLOCKED |
| Market metadata refresh | PARTIAL | PARTIAL | PASS | BLOCKED |
| Ticker volume/change/spread scan | PARTIAL | PARTIAL | PASS | BLOCKED |
| 1m/5m/15m/1h OHLCV collection | PARTIAL | PARTIAL | PARTIAL | BLOCKED |
| Data freshness/integrity validation | PARTIAL | PARTIAL | PASS | PARTIAL |
| Order book/liquidity analysis | PARTIAL | PARTIAL | PARTIAL | BLOCKED |
| Momentum/mean-reversion/breakout/volatility strategies | PARTIAL | PARTIAL | PARTIAL | NOT IMPLEMENTED |
| Strategy ensemble/conflict/correlation handling | PARTIAL | PARTIAL | PARTIAL | NOT IMPLEMENTED |
| Signal opportunity net-return ranking | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED |
| Portfolio allocator/reservation/correlation/concentration | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED |
| Equity-based paper risk sizing | PARTIAL | PASS | PASS | PASS |
| Futures leverage/margin/liquidation risk | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED |
| Daily-loss/drawdown entry gates | PARTIAL | PASS | PASS | PASS |
| Paper account/position simulator | PARTIAL | PASS | PASS | PASS |
| Authenticated BingX account access | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| Live order gateway/order lifecycle | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| Exchange protective orders/position manager | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| Funding/fees/liquidation reconciliation | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| SQLite paper persistence/restart | PARTIAL | PASS | PASS | PASS |
| Exchange reconciliation/restart recovery | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| START/STOP dashboard controls | PARTIAL | PARTIAL | PASS | PARTIAL |
| Server process restart service examples | PARTIAL | PARTIAL | PARTIAL | PARTIAL |
| Health monitoring/watchdog | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED |
| Dashboard account/auth/access control | PARTIAL | PARTIAL | PARTIAL | PARTIAL |
| Backtest/walk-forward research | PARTIAL | PARTIAL | PASS | NOT IMPLEMENTED |
| Credential storage/rotation/permissions | NOT IMPLEMENTED | NOT IMPLEMENTED | NOT IMPLEMENTED | BLOCKED |
| CI/dependency/security analysis | PARTIAL | PARTIAL | PARTIAL | PARTIAL |

## Findings and required corrections

### F1 — BingX private execution and official API verification: BLOCKED

1. **Files:** `onyx_quantx/exchanges.py`, `onyx_quantx/engine.py`, `onyx_quantx/paper.py`.
2. **Missing:** Authenticated balance/position/order APIs, futures order placement/cancel/status, position mode, leverage/margin mode, stop/conditional orders, fees/funding, exchange-side liquidation fields and reconciliation.
3. **Reason:** `Venue` initializes CCXT without API keys and uses public methods only. There are no order methods or private account call sites in the repository. A local CCXT version advertising unified capabilities is not verification against the official BingX API contract.
4. **Blocker/evidence:** `https://bingx-api.github.io/docs/` could not be fetched because DNS resolution failed in the session; `bingx-api.github.io`, `developer.bingx.com` and `open-api.bingx.com` returned no DNS addresses. A one-shot scan reached the BingX contracts URL but returned `UNIVERSE_SCAN_ERROR`. No demo account/environment credentials were available.
5. **Correction:** Restore official docs/network access; select BingX’s supported demo environment; implement authenticated methods through CCXT or the verified API contract; keep production credentials/orders disabled.
6. **Proof required:** Contract tests against the documented request/response shape, mocked signed API cases, then controlled demo tests for market/limit/conditional order lifecycle, partial fills, cancel/timeout reconciliation, balances, positions, fees, funding and protective order persistence. No live-order test in CI.

### F2 — Scanner does not meet the full opportunity-selection requirement: PARTIAL

1. **File:** `onyx_quantx/exchanges.py`; integration in `onyx_quantx/engine.py`.
2. **Missing:** Separate gainer/loser/popularity rankings, funding/open-interest inputs, expected net profitability ranking, regime/context ranking, and confirmation that ticker volume semantics match BingX perpetual quote volume.
3. **Reason:** `scan_perpetuals()` filters metadata-qualified symbols on quote volume and spread and sorts by volume then absolute 24-hour percentage change. The engine takes the first 50; it is a liquidity/activity shortlist, not a profitability selector. Instrument metadata refreshes after a five-minute cache TTL, not on every scan.
4. **Dependency/blocker:** Live BingX ticker/market semantics were not available to verify; funding/open-interest APIs are not called.
5. **Correction:** Validate ticker units and funding/OI fields against official docs and demo/public endpoints; include explicit gainers and losers, execution cost and signal-based ranking; remove unavailable or unsuitable markets on refresh.
6. **Proof required:** Mock tests for top gainers, losers, illiquid/wide-spread exclusion, symbol delisting/metadata refresh and net-cost ranking; demo/public integration test when reachable.

### F3 — Strategy formulas and integration are research-only: PARTIAL

1. **Files:** `onyx_quantx/indicators.py`, `onyx_quantx/strategies.py`, `onyx_quantx/engine.py`, `tests/test_core.py`.
2. **Missing:** Formal strategy calibration, out-of-sample edge evidence, cost/funding-aware opportunity score, invalidation/expiry metadata, persistent signal attribution history, and exhaustive threshold/side tests for each strategy.
3. **Reason:** Signals are hand-coded heuristic conditions; scores are explicitly not probabilities. `engine` does connect six signal functions to `ensemble`, but `arbitrage_diagnostic()` is not called and is not a futures strategy. The backtest CLI runs only `momentum`.
4. **Correction:** Freeze strategy contracts, define signal schemas and exit/expiry semantics, calibrate without leaking future data, and route all candidates through central allocation/risk.
5. **Proof required:** Per-strategy long/short boundary and adverse-input tests, no-lookahead tests, correlation/conflict tests, transaction-cost/funding sensitivity, and disjoint out-of-sample evaluation with reproducible data.

### F4 — The portfolio/risk layer is not a futures allocator: NOT IMPLEMENTED

1. **Files:** `onyx_quantx/risk.py`, `onyx_quantx/paper.py`.
2. **Missing:** Available/used/reserved margin, leverage, maintenance margin, liquidation distance, correlated/asset/exchange/strategy concentration, pending-order reservations, multi-instrument allocation and emergency liquidation/suspension.
3. **Reason:** `size_position()` calculates spot-style notional from equity, stop percentage, costs, current gross exposure and available cash. `PaperBroker` debits full notional as cash. Only one row per symbol is permitted; no leverage factor or margin exists.
4. **Correction:** Add instrument specifications and linear perpetual accounting, central portfolio state, margin/risk reservation transaction and an explicit, fail-closed futures risk approval object.
5. **Proof required:** Long/short notional and margin arithmetic, leverage caps, maintenance/liquidation boundary tests, multiple positions and pending reservations, compounding after fees/funding, cross-position exposure and rejection tests.

### F5 — No live execution or exchange position protection: NOT IMPLEMENTED

1. **Files:** no execution-gateway module exists; `onyx_quantx/paper.py` is explicitly simulated.
2. **Missing:** Order types, precision/minimum validation, duplicate idempotency keys, state machine, partial fills, cancel/reject/unknown states, timeout reconciliation and exchange-side stops/targets.
3. **Reason:** `PaperBroker.open_position()` immediately records a complete simulated fill; no `orders`/`fills` table or CCXT private method is called.
4. **Correction:** Implement an isolated authenticated BingX gateway only after F1 verification; persist every order transition and reconcile before any retry; leave live activation fail-closed.
5. **Proof required:** Mock every lifecycle/error outcome, including timeout after server acceptance and duplicate client IDs; controlled demo execution with no live credentials.

### F6 — Persistence is limited to paper accounts and event rows: PARTIAL

1. **File:** `onyx_quantx/paper.py`.
2. **Present schema:** `account`, `positions`, `trades`, `events`, `operating_state`. `positions.symbol` is unique. SQLite uses WAL, busy timeout, and `BEGIN IMMEDIATE` for critical broker/state paths.
3. **Missing:** Orders, fills, equity history, independent signal/strategy tables, fees/funding ledgers, exchange balances/positions, migration version/table/indexes, backup/restore automation and cross-process exchange/local reconciliation.
4. **Correction:** Design additive versioned migrations and an exchange snapshot/reconciliation ledger after the live API contract is known.
5. **Proof required:** Migration idempotence, backup/restore, concurrent state changes, transaction rollback, exchange/local divergence and crash/restart consistency tests.

### F7 — START/STOP and service behavior are paper-only and only partly observable: PARTIAL

1. **Files:** `onyx_quantx/dashboard.py`, `onyx_quantx/engine.py`, both `deploy/systemd/*.service`.
2. **Present:** START/STOP persist desired paper state. Entry creation rechecks RUNNING in a DB transaction. STOP blocks new paper entries and retries paper close at a fresh quote; a RUNNING state is read again after restart. Dashboard has exactly two buttons.
3. **Missing:** Live order cancellation/protection policy, actual exchange reconciliation before resume, truthful running/feed health, application health watchdog and process-level end-to-end service test.
4. **Reason:** Dashboard health fields are hard-coded `not_observed`; systemd uses `Restart=always` but no `WatchdogSec`/notify health. `systemd-analyze verify` could not verify units because configured executable `/opt/onyx-quantx/.venv/bin/python` does not exist in this environment; units were not installed. RUNNING status currently means the loop executed, not that market data or exchange operations succeeded.
5. **Correction:** Add service heartbeat/health state, stale heartbeat detection, validated deployment paths and watchdog; live STOP must reconcile/cancel entries and preserve exchange stops or deterministically flatten via documented policy.
6. **Proof required:** Real subprocess/service restart test, missed heartbeat, dashboard disconnection, network outage/recovery, STOP during entry race, unavailable closing quote and persisted RUNNING/STOPPED tests.

### F8 — Dashboard/auth and credential controls are not live-ready: PARTIAL

1. **File:** `onyx_quantx/dashboard.py`; UI in `web/index.html`.
2. **Present:** Remote binding requires a 32-character token; remote requests use bearer auth; cross-origin POST with a mismatched Origin is rejected; UI has two operational buttons and escapes displayed values.
3. **Missing:** User/session identity, rate limiting, CSRF rejection for missing Origin, TLS, secure credential manager/rotation, permission verification and secret redaction for exchange errors.
4. **Reason:** Localhost requests are unauthenticated by design, `Origin` is accepted when absent, and no exchange credential exists in the code.
5. **Correction:** Keep UI loopback/SSH-tunnel only or implement authenticated session controls with strict same-origin/CSRF policy; add a server-side secrets manager only with owner-approved format and permissions.
6. **Proof required:** Authentication/authorization matrix, missing/forged Origin cases, rate limits, secret-redaction tests, file mode/owner/rotation tests; never store exchange secrets in SQLite or browser state.

### F9 — Market data and service observability: PARTIAL

1. **Files:** `onyx_quantx/exchanges.py`, `engine.py`, `dashboard.py`.
2. **Present:** CCXT rate limiter enabled, network/timeouts retry up to three times, ticker/order-book/candle freshness checks, and candle continuity checks in `candle_frame()`.
3. **Missing:** Websocket/feed health, backoff/jitter across service cycles, independent lower-timeframe staleness tests at live endpoint, feed gap repair, and dashboard health signals. On universe scan failure, the CLI returns a report containing `UNIVERSE_SCAN_ERROR`; this one-shot is not an operational health pass.
4. **Correction:** Instrument actual feed liveness and failures; expose health timestamps; implement bounded reconnect/backoff and stale-data policy; never allow entry from mixed-timeframe stale data.
5. **Proof required:** Mock transient/permanent errors, missing OHLCV bars, stale metadata, rate-limit responses, recovery and health-state transitions.

### F10 — Backtest limitations: PARTIAL

1. **File:** `onyx_quantx/backtest.py`.
2. **Present:** Chronological signal evaluation, next-open entries, stop-first same-bar collision, fee/slippage, walk-forward folds with prior train history and parameter reports.
3. **Missing:** Perpetual funding/margin/liquidation, partial fills, multi-symbol/multi-strategy shared portfolio, pending reservations, historical data acquisition and demonstrated out-of-sample performance.
4. **Reason:** Docstring explicitly calls the simulator “single-position spot-style”; it cannot validate the requested perpetual futures strategy.
5. **Correction:** Build an event-driven multi-market futures simulator from verified instrument/funding rules; do not report results as evidence before reproducible historical data and holdout analysis.
6. **Proof required:** Funding timestamps/payments, margin/liquidation, cross-symbol allocation, data partition leakage, synthetic boundary tests and reproducible benchmark/holdout runs.

### F11 — Dependency/security/static validation: PARTIAL

1. **Files:** `requirements.txt`, `pyproject.toml`, `.github/workflows/ci.yml`.
2. **Missing:** Pinned lock/constraints, dependency vulnerability report, lint/type-check gates, completed CI run for current head.
3. **Reason:** Two declared direct deps (`numpy`, `python-dotenv`) have no direct source import; all ranges are open. `pip-audit`, Bandit, Ruff and mypy were not installed. GitHub CI is `action_required`; code scanning has no analysis.
4. **Correction:** Remove truly unused direct deps, define a supported lock strategy, add lint/type/security steps and obtain CI approval/run results.
5. **Proof required:** Clean installs on each supported Python, repeatable lock resolution, vulnerability scan output, lint/type outputs and green CI on the exact commit.

## Exact verification performed

| Command/check | Result |
|---|---|
| `.venv/bin/python -m unittest discover -s tests -v` | **59 tests passed** after adding candle gap/staleness/order integrity tests |
| `.venv/bin/python -m compileall -q onyx_quantx tests` | Passed |
| `.venv/bin/python -m pip check` | `No broken requirements found.` |
| `python -m venv /tmp/onyx-quantx-clean-audit`; install `requirements.txt`; `pip install --no-deps .`; reinstall latest source; run `cd /tmp && ...python -m unittest discover -s /root/ONYX-QUANT-X/tests -v` | Fresh Python 3.12 install/build succeeded; **59 tests passed against the installed distribution** |
| `.venv/bin/python -m pip wheel . --no-deps --wheel-dir /tmp/onyx-audit-wheel` | Wheel built; package files and `web/index.html` present |
| `cd /tmp && /tmp/onyx-quantx-clean-audit/bin/python` importing installed package/dashboard | Installed version `0.5.1`; dashboard asset found under venv prefix |
| `PAPER_DB_PATH=/tmp/onyx-quantx-audit.db .venv/bin/python -m onyx_quantx --once` | Paper account remained USD 100, zero positions, no live orders; public universe scan returned `UNIVERSE_SCAN_ERROR` from `bingx GET https://open-api.bingx.com/openApi/swap/v2/quote/contracts?...` |
| `gh api repos/.../secret-scanning/alerts --jq 'length'` | `0` repository alerts |
| `gh api repos/.../code-scanning/alerts` | HTTP 404: `no analysis found` |
| `gh run view 51889245825 ...` | `conclusion=action_required`, `jobs=[]`; no CI pass |
| `systemd-analyze verify deploy/systemd/*.service` | Failed because `/opt/onyx-quantx/.venv/bin/python` is absent on this host; units not deployed |
| pip-audit/Bandit/Ruff/mypy availability check | All unavailable; corresponding scans/checks not run |
| BingX official docs/DNS attempt | Official docs/API hosts unresolved from this session; no demo credentials/environment |

No live order, authenticated endpoint, testnet order, production database or VPS deployment was accessed. The current branch therefore **fails acceptance** for the requested autonomous BingX perpetual-futures platform. The blockers and corrections above are required before any production authorization.

## Post-audit implementation and acceptance status

**Implementation commit:** `6abbb754f220cd6040837066667c565c556162a2`
**Branch:** `feat/onyx-autonomous-platform`
**Production result:** **NOT GREEN — do not enable live trading or deploy.**

The implementation adds an additive SQLite `engine_health` table and
`PaperBroker.record_engine_health()`, `heartbeat_engine()` and
`engine_health()` methods in `onyx_quantx/paper.py`. `PaperTradingEngine`
records scan outcomes and refreshes its heartbeat while scanning;
`dashboard.py` now returns the persisted status instead of placeholder health
strings. `web/index.html` displays the engine and public-market-data states
without implying authenticated exchange connectivity. `README.md` documents
the new telemetry. Tests cover health classification, persistence, stale
heartbeats, additive table creation for an existing database, and dashboard
state output.

| Requested requirement | Status | Current evidence and files | Remaining acceptance blocker |
|---|---|---|---|
| Repository audit and pipeline trace | PARTIAL | Repository inventory, pipeline trace, findings and original acceptance matrix above; source, tests, configuration, deployment units and dashboard reviewed | Audit identifies gaps; it does not mean every gap is implemented |
| Authenticated BingX USDT perpetual trading | BLOCKED | `onyx_quantx/exchanges.py` remains public-data-only; `config.py` rejects non-paper mode; `SECURITY.md` prohibits credentials | Official docs could not be resolved from this session; no demo account or credentials; no private endpoint, order gateway or verified authenticated execution |
| Financial/margin/liquidation calculations | NOT IMPLEMENTED | `risk.py`, `paper.py` and `backtest.py` remain spot-style models | No verified BingX contract/margin tiers, leverage, maintenance-margin, funding, liquidation or precision model |
| Autonomous scanner | PARTIAL | `exchanges.py` discovers active linear USDT swaps, filters public tickers and refreshes metadata; `engine.py` validates closed 1m/5m/15m/1h candles | No verified authenticated market metrics, funding/open-interest or comprehensive activity ranking; no external market-data acceptance |
| Strategy mathematics and validation | PARTIAL | `indicators.py`, `strategies.py`, `backtest.py`; chronological walk-forward utilities and tests exist | Heuristics have no independent out-of-sample profitability evidence; futures costs/funding/margin and full strategy coverage remain absent |
| Dynamic capital allocation | PARTIAL | `risk.py` and `paper.py` size paper entries from current equity/cash and compound closed P&L | No futures available/reserved margin, pending-order reservations, multi-symbol coordinated allocator or actual account equity |
| Central risk engine | PARTIAL | `PaperBroker.open_position()` applies paper equity, cash, notional, gross-exposure, daily-loss and drawdown gates | No futures leverage, correlation, max-open-position, exchange-connection or verified exchange-side protection controls |
| Persistent order lifecycle and reconciliation | NOT IMPLEMENTED | No live order/fill tables or exchange order methods exist | No CREATED-to-UNKNOWN lifecycle, duplicate idempotency, partial fills, cancellation, timeout reconciliation or restart recovery against BingX |
| Independent server operation and health | PARTIAL | `engine.py`, `paper.py`, systemd examples; persistent desired state remains; commit above adds heartbeat and scan health | No installed/verified host, watchdog, exchange reconciliation or live-position safe-stop policy |
| Dashboard requirements | PARTIAL | `dashboard.py` and `web/index.html`: two controls, paper account and persisted engine/public-data health | No authenticated account, live orders, margin, funding, full position/order display or exchange errors |
| Security and credential handling | PARTIAL | `config.py`, `dashboard.py`, `SECURITY.md`; no exchange credentials exist and live mode is rejected | No secure credential manager or authenticated private integration; GitHub secret-alert endpoint showed zero open repository alerts but is not a scan of this uncommitted diff |
| Complete testing and demo verification | PARTIAL | 63 local unit tests; `compileall`, `pip check`, and wheel build succeeded; mocked exchange tests are not live verification | No BingX demo tests, authenticated integration, futures accounting, order lifecycle, live reconciliation, end-to-end server acceptance or profitability evidence |
| Staging, production and deployment | PASS (scope held) | Change was pushed only to `feat/onyx-autonomous-platform`; no merge or deployment was performed | No release/production approval; branch is not production-ready |
| Production green-light | FAIL | This report and the code explicitly retain paper-only mode | Mandatory authenticated-demo evidence and the unimplemented futures/execution/risk/reconciliation stack remain absent |

### Verification for the implementation commit

| Check | Result |
|---|---|
| `/tmp/onyx-quantx-env/bin/python -m unittest discover -s tests -v` from repository root | **63 tests passed** |
| `python -m compileall -q onyx_quantx tests` | Passed |
| `python -m pip check` | `No broken requirements found.` |
| `python -m pip wheel . --no-deps` | Wheel built successfully |
| `git diff --check` | Passed |
| GitHub CI for implementation SHA `6abbb754f220cd6040837066667c565c556162a2` | **`action_required`, completed with no jobs**; not a CI pass |
| Official BingX documentation fetch | Blocked by DNS resolution failure |
| BingX demo/authenticated order verification | Not run; no demo environment or credentials available |
| Real-money order / production deployment | Not run |

Passing local tests and a successful package build do not establish exchange
connectivity, production safety or strategy profitability. Do not report
GREEN until every blocker above has independent supporting evidence.
