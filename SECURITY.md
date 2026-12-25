# Security and operating boundary
- Research-only: no authenticated/private exchange endpoints and no order placement functions.
- Never store exchange secrets in source, terminal history, screenshots or chat.
- Bind local services to loopback unless access controls and TLS are deliberately configured.
- Treat market data as untrusted input; malformed or stale snapshots must fail closed.
