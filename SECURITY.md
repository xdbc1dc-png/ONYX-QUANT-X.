# Security and operating boundary

- **Paper trading only.** There is no authenticated/private exchange endpoint,
  credential manager, live execution gateway or real order-submission function.
- Never store exchange secrets in source, terminal history, screenshots, logs
  or the SQLite trading database. Do not add credentials to this project.
- The dashboard binds to loopback by default. Remote binding requires an
  explicit host and a 32-character `DASHBOARD_TOKEN`; remote requests must use
  a Bearer authorization header. Prefer an SSH tunnel and TLS-terminating
  reverse proxy over public exposure.
- Do not publish account data to GitHub Pages or another public static host.
- Treat market data as untrusted input. Invalid/crossed quotes and malformed
  OHLCV are rejected by the scanner/strategy validation path. Do not bypass
  validation to force a trade.
- `PAPER_START_USD` applies only when the SQLite account is first created.
  Restarting with a different value does not overwrite the recorded account.
- Back up the SQLite database before any future schema migration or deployment.
  This release makes no destructive schema migration.

Report suspected vulnerabilities privately to the repository maintainers.
