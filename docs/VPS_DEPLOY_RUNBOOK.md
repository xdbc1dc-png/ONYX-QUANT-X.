# ONYX QUANT-X — VPS Deploy Runbook (BingX VST Demo Activation)

Status: prepared 2026-12-29. Fixes verified locally against live VST (read-only
reconcile + engine cycle). **Not yet deployed to the VPS.** VST demo only —
real-money trading stays disabled (`LIVE_TRADING_ENABLED=false` always).

## What was broken (root causes, proven)

1. **Signature mismatch (code 100001).** `BingXClient` signed the
   alphabetically-sorted query string but sent it in insertion order. BingX
   (VST included) verifies HMAC over the query string *as sent*, so every
   signed request failed. It also signed `None` parameters (e.g. `symbol=`)
   that are omitted from the URL.
2. **Hidden diagnostics.** The client discarded BingX's business message, so
   the VPS only ever showed a generic `BingXAPIError`.
3. **Infinite startup sleep.** `LiveTradingEngine.run_forever()` slept forever
   on any startup/reconcile failure, so systemd reported "active" while
   trading was permanently blocked.
4. **Wrong service mode.** The shipped `onyx-quantx-engine.service` forces
   `TRADING_MODE=PAPER` with demo flags off — it can never run the DEMO engine.
5. **VST open-orders shape.** VST returns `{"orders": [...]}`; `reconcile()`
   expected a bare list and aborted.

## Database: why GitHub is not the live database

GitHub is a code/backup store, not a database server. The engine needs a
local SQLite file with WAL locking, atomic transactions, and sub-second
writes every ~30s cycle; committing that file to git would corrupt/lose
updates, leak account history into a public repo, and cannot enforce
single-instance locking. The repo `.gitignore` already excludes `*.db*` —
keep it that way.

Correct setup (already the project design):

- **Live DB:** `/var/lib/onyx-quantx/active/onyx.db` on the VPS only.
- **Backups:** `deploy/backup.sh` / the upgrade script's backup step writes
  timestamped copies under `/var/backups/onyx-quantx/` on the VPS.
- **Off-VPS copy (optional, encrypted):** copy a backup snapshot to a
  *private* GitHub repo as an encrypted archive, or to GitHub Releases on a
  private repo — never the raw `.db` in this public repo, and never while
  the engine is writing (use the backup script's snapshot).

## Deploy steps (on the VPS, as root)

```bash
# 1. Deploy the fixed release with the upgrade script.
#    This stops services, backs up + migrates a COPY of the database,
#    installs the DEMO/VST unit as onyx-quantx-engine.service (no separate
#    manual unit copy anymore), disables units, and leaves them STOPPED.
#    If deployment aborts, previously-running services are restarted.
#    Stage a trusted checkout of the exact release first, then from it:
sudo ./deploy/upgrade-release.sh <reviewed-tag-or-commit> git@github.com:xdbc1dc-png/ONYX-QUANT-X..git
# Verify the printed backup path exists before continuing:
ls -lh /var/backups/onyx-quantx/

# 2. Credentials: ensure ONLY these names, file 600 root:root, never echo values
sudo install -d -o root -g root -m 700 /etc/onyx-quantx
sudoedit /etc/onyx-quantx/credentials.env
#   BINGX_API_KEY=...            (the ONYX QUANT-X – VST & Perp key)
#   BINGX_API_SECRET=...         (its secret — paste locally on the VPS only)
sudo chown root:root /etc/onyx-quantx/credentials.env
sudo chmod 600 /etc/onyx-quantx/credentials.env
# verify names without printing values:
cut -d= -f1 /etc/onyx-quantx/credentials.env

# 3. Confirm the upgrade installed the DEMO unit (integrated step — the
#    upgrade script already installed it and ran daemon-reload):
grep -E 'TRADING_MODE|LIVE_TRADING_ENABLED|BINGX_BASE_URL' /etc/systemd/system/onyx-quantx-engine.service
#    Must show TRADING_MODE=DEMO, LIVE_TRADING_ENABLED=false,
#    BINGX_BASE_URL=https://open-api-vst.bingx.com. If it shows PAPER,
#    STOP: do not start; re-run the fixed upgrade script.
systemd-analyze verify /etc/systemd/system/onyx-quantx-engine.service || true

# 4. Preflight, then start
sudo systemctl stop onyx-quantx-engine.service || true
sudo /opt/onyx-quantx/current/deploy/engine-preflight.sh
sudo systemctl enable --now onyx-quantx-engine.service
sudo journalctl -u onyx-quantx-engine.service -f
```

Expected logs: startup attempts log `AUTHENTICATION_BLOCKED` with business
code only on failure; on success the engine reconciles (100 VST snapshot)
and waits for an operator START. **The service showing `active` is not
proof of trading** — check the dashboard/health state.

Also start the dashboard (installed disabled by the upgrade):

```bash
sudo systemctl enable --now onyx-quantx-dashboard.service
sudo systemctl is-active onyx-quantx-engine.service onyx-quantx-dashboard.service
```

Note on `systemctl show` pager: in a fresh SSH session `less` may open;
press `q` to return, or prefix commands with `SYSTEMD_PAGER=cat`.

## Controlled VST lifecycle verification

After read-only preflight, run the bounded verifier only with the existing
`credentials.env`; it forces DEMO/VST settings, refuses pre-existing exchange
state, submits one minimal LONG entry, verifies the exact fill plus STOP_LOSS
and TAKE_PROFIT, closes and cancels them, reconciles flat state, and records a
durable `DEMO_VST_LIFECYCLE_VERIFIED` audit event. Re-running is idempotent
after that event. It never accepts the production URL:

```bash
sudo CREDENTIALS_FILE=/etc/onyx-quantx/credentials.env \
  /opt/onyx-quantx/current/deploy/vst-demo-lifecycle.sh \
  --execute --symbol BTC-USDT --quantity <small-approved-quantity>
```

The verifier requires `TRADING_MODE=DEMO`, `LIVE_TRADING_ENABLED=false`,
`BINGX_DEMO_MODE=true`, and `DEMO_TRADING_ENABLED=true`; do not print or copy
credential values. The engine remains halted until the persistent audit event
is present and valid.

## Operator START (required, by design)

A fresh/restarted engine defaults to `STOPPED` and refuses START until
reconciliation is fresh (`READY` health, <30s old). Use the dashboard
START control (authenticated) — do not edit the DB by hand. On the first
RUNNING cycle the engine will still halt with
`Demo entry disabled: risk and protection lifecycle not verified`
until the durable lifecycle audit is genuinely verified.
That halt is the safety system working, not a bug.

## Completion gates (Master Spec §30)

| Gate | Status after this deploy |
| --- | --- |
| 1 Infrastructure | PASS once preflight + unit + logs verified on VPS |
| 2 Exchange connectivity | PASS — proven locally vs live VST (balance/positions/orders/market data); re-confirm on VPS |
| 3 Demo execution | NOT TESTED — run the controlled VST lifecycle verifier; never force an in-memory gate |
| 4 Automatic recovery | PARTIAL — bounded backoff + systemd restart added; interruption/reboot test still required |
| 5 Extended operation | NOT TESTED — 24h observation (§32) still required |

## Rollback

```bash
sudo systemctl stop onyx-quantx-engine.service
# restore previous release with the existing rollback script:
sudo deploy/rollback-release.sh <previous-release>
sudo systemctl start onyx-quantx-engine.service
```

Never delete or replace `/var/lib/onyx-quantx/active/onyx.db` as a shortcut;
restore from `/var/backups/onyx-quantx/` only via the restore script.

## 2026-12-29 local verification (sandbox, live VST read-only)

- Test suite: 197 passed, 10 skipped (merged main incl. PR #31; the earlier
  185 figure was the pre-#31 count — see CI on the merged commit).
- `bingx_preflight.check_demo`: connectivity/auth/market/account OK
  (`futures_trading_permission: NOT_VERIFIED` until Gate 3).
- Engine `reconcile()` against VST: PASS (100.0000 VST equity/available
  margin, 0 positions, 0 open orders). Operator START accepted after READY
  health; first cycle correctly halted at `DEMO_ENTRY_VERIFIED=False`.
- Live database location: VPS `/var/lib/onyx-quantx/active/onyx.db`
  (created/checked by `deploy/engine-preflight.sh` -> `deploy/database.py
  startup`). GitHub stores code only; never commit the raw DB (see
  `.gitignore`). Off-VPS backups: encrypted snapshots only.

## 2026-12-29 deployment-script defects (fixed after first VPS attempt)

The first VPS deployment stopped at service-stop verification:
`onyx-quantx.service (inactive, pid 0, tasks [not set])`. systemd reports
`TasksCurrent` as `[not set]` for units without cgroup accounting; the old
script treated that as a failed shutdown. The existing release
(`release-CCJ4dYka`), database (264 KB), pointer, verified backup, and
credentials (600) were all untouched — failure occurred before migration
and pointer activation. Fixes in `deploy/service-control.sh` /
`deploy/upgrade-release.sh`:

1. `[not set]` TasksCurrent is accepted only with `inactive` + MainPID 0;
   numeric tasks > 0 or a live PID still abort.
2. Services active before deployment are recorded and restarted if the
   deployment aborts (EXIT trap); a successful deployment still leaves
   services stopped and disabled for manual review.
3. The upgrade installs `onyx-quantx-engine-demo.service` AS
   `onyx-quantx-engine.service` (and verifies it against the staged
   release), so the PAPER unit can no longer be left installed by mistake.

To resume: deploy the fixed release (commit containing these fixes) with
the same command. The staged `e427af3` checkout does not need rebuilding;
the upgrade script re-fetches the requested commit.

## Direct VPS dashboard access (no Termux tunnel)

The mobile app connects straight to this VPS — no SSH tunnel/Termux needed.
One-time VPS setup (do this once, after deploying a release that contains
`DASHBOARD_TOKEN` cookie login in `onyx_quantx/dashboard.py`):

```bash
# 1. Generate a long dashboard token and store it (never commit it):
TOKEN=$(openssl rand -hex 32)
sudo bash -c "grep -q '^DASHBOARD_TOKEN=' /etc/onyx-quantx/credentials.env \
  && sed -i \"s/^DASHBOARD_TOKEN=.*/DASHBOARD_TOKEN=$TOKEN/\" /etc/onyx-quantx/credentials.env \
  || echo \"DASHBOARD_TOKEN=$TOKEN\" >> /etc/onyx-quantx/credentials.env"
sudo chmod 600 /etc/onyx-quantx/credentials.env
#    ^^^ NOTE the printed value: paste it into the app's "Dashboard access token" box.
#    (It is only echoed by `openssl rand` into $TOKEN; re-print safely with:
#     sudo grep '^DASHBOARD_TOKEN=' /etc/onyx-quantx/credentials.env)

# 2. Open the dashboard port in the firewall (dashboard port, default 8765):
sudo ufw allow 8765/tcp   # or: sudo ufw allow <DASHBOARD_PORT>/tcp

# 3. Install the updated unit (binds 0.0.0.0, reads DASHBOARD_TOKEN) and restart:
sudo install -m 644 /opt/onyx-quantx/current/deploy/systemd/onyx-quantx-dashboard.service \
  /etc/systemd/system/onyx-quantx-dashboard.service
sudo systemctl daemon-reload
sudo systemctl restart onyx-quantx-dashboard.service
sudo systemctl status onyx-quantx-dashboard.service
```

App settings (Connection screen):
- Protocol: `http` (or `https` if a reverse proxy is added later)
- VPS address: this server's public IP/hostname (e.g. `169.58.252.19`)
- Port: `8765` (must match `DASHBOARD_PORT` if changed)
- Dashboard access token: the `DASHBOARD_TOKEN` value above (≥32 chars).
  The app opens `http(s)://<host>:<port>/?token=<token>`; the dashboard
  replies with an HttpOnly cookie + redirect to `/`, so the token never
  stays in the address bar and the dashboard's own API calls work.

Security notes:
- Plain `http://` over the internet exposes the token once in the login URL
  and the session cookie in cleartext. Use this only as a stepping stone:
  put an HTTPS reverse proxy (e.g. Caddy/nginx + TLS) in front of 8765 and
  switch the app Protocol to `https` (port 443) — the token flow is identical.
- Never paste BingX API keys or the SSH private key into the app. Only the
  dashboard token belongs there.
- The trading engine is untouched by this change and keeps running on the
  VPS independently of the phone/app/dashboard.
