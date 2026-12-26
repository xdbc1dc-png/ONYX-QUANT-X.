# Ubuntu 24.04 deployment and BingX credentials

Do not send API keys to GitHub, Copilot, ChatGPT, an issue, a terminal
recording, or anyone else. Enter them directly on the VPS over a trusted
terminal. Never put them in commands, shell history, `engine.env`, or source.
Use BingX read and Professional Futures Trading permissions only; never grant
withdrawal or transfer permissions. Apply an IP whitelist where available.

## Install

As an administrator, stage the reviewed application at `/opt/onyx-quantx`.
For example, from a trusted source checkout:

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip sqlite3
sudo useradd --system --home /opt/onyx-quantx --shell /usr/sbin/nologin onyx
sudo install -d -o onyx -g onyx -m 750 /opt/onyx-quantx /var/lib/onyx-quantx
# Copy the reviewed release into /opt/onyx-quantx first.
cd /opt/onyx-quantx
sudo -u onyx python3 -m venv .venv
sudo -u onyx .venv/bin/pip install -r requirements.txt
sudo install -d -o root -g root -m 700 /etc/onyx-quantx
sudo install -o root -g root -m 600 .env.example /etc/onyx-quantx/engine.env
sudo ./deploy/setup-credentials.sh
sudo install -m 644 deploy/systemd/onyx-quantx-*.service /etc/systemd/system/
sudo systemctl daemon-reload
```

`setup-credentials.sh` creates `/etc/onyx-quantx/credentials.env` as
`root:root`, mode `0600`; it does not overwrite existing contents. The systemd
manager loads this file into the engine environment. The dashboard does not
load it and explicitly removes these variables, even if they were mistakenly
set in `engine.env`. Environment variables are visible to privileged local
processes and systemd; protect the VPS and restrict administrative access.

Enter credentials locally with an editor that does not create backups:

```bash
sudo nano --nonewlines /etc/onyx-quantx/credentials.env
```

Enter exactly these two lines, replacing the placeholders **inside the editor**:

```env
BINGX_API_KEY=replace-locally
BINGX_API_SECRET=replace-locally
```

Do not use the example placeholders as credentials. Save and exit, then check
permissions without printing the contents:

```bash
sudo chown root:root /etc/onyx-quantx/credentials.env
sudo chmod 600 /etc/onyx-quantx/credentials.env
sudo stat -c '%U:%G %a %n' /etc/onyx-quantx/credentials.env
```

## Demo first: read-only authentication check

Edit `/etc/onyx-quantx/engine.env` locally and set:

```env
TRADING_MODE=PAPER
LIVE_TRADING_ENABLED=false
BINGX_DEMO_MODE=true
BINGX_BASE_URL=https://open-api-vst.bingx.com
ONYX_DB_PATH=/var/lib/onyx-quantx/onyx.db
DASHBOARD_HOST=127.0.0.1
```

Install demo credentials in the separate file as above. Run:

```bash
sudo systemctl start onyx-quantx-demo-check.service
sudo systemctl status --no-pager onyx-quantx-demo-check.service
```

This sends only public and authenticated **read** requests to the demo host:
server time, BTC-USDT contracts and book, VST balance and futures positions.
It prints only status, not account values. A successful account/positions read
verifies authentication and futures read access, **not** trading permission.
The check never submits a test or real order. Verify Professional Futures
Trading permission in BingX's account settings; a controlled demo order
lifecycle requires an additional owner-run test. Demo autonomous trading is
not enabled by this change; the existing live engine rejects demo mode.

## Production status

Do not configure or activate production trading with this revision. A
source-level guard keeps live entries disabled; setting `LIVE_TRADING_ENABLED`
does not override it. The exchange execution lifecycle and protection lifecycle
are connected to reconciliation and central risk, but autonomous demo and
production order behavior have not been verified. The read-only demo preflight
does not exercise order permissions or trading.

The engine disarms on restart. A fresh dashboard START is required, but START
currently halts rather than enabling entries. STOP retains recognized active
protection while attempting to close positions. It halts rather than guessing
when an order cannot be classified, cancellation is unconfirmed, a position
remains open, or any order remains after flattening. Inspect and manage
uncertain exchange state directly on BingX. Keep the dashboard on loopback; use
an SSH tunnel or an authenticated HTTPS reverse proxy.

## Demo acceptance runner

The runner is read-only unless `--execute` is supplied. It refuses production
configuration, missing credentials and missing demo quantity.

```bash
export BINGX_DEMO_MODE=true
export BINGX_BASE_URL=https://open-api-vst.bingx.com
export LIVE_TRADING_ENABLED=false
export DEMO_TRADING_ENABLED=true
python -m onyx_quantx.bingx_acceptance \
  --symbol BTC-USDT \
  --output /tmp/onyx-demo-readonly.json
python -m onyx_quantx.bingx_acceptance \
  --execute --symbol BTC-USDT --quantity 0.001 \
  --leverage 5 --margin-mode ISOLATED \
  --output /tmp/onyx-demo-acceptance.json
```

The report contains redacted status evidence only. Keep the report owner-side;
do not upload credentials or raw exchange payloads. Process restart and fresh
START remain separate engine actions and are not claimed by the runner.

## Release installation, upgrade and rollback

Installation and upgrade stop the engine during database backup and migration.
The database path is preserved and never deleted.

```bash
sudo deploy/install-release.sh <tag-or-commit> <owner-repository-url>
sudo deploy/upgrade-release.sh <tag-or-commit> <owner-repository-url>
sudo deploy/rollback-release.sh <previous-tag-or-commit> <owner-repository-url>
```

These scripts do not write API credentials or change `TRADING_MODE`,
`LIVE_TRADING_ENABLED` or `DEMO_TRADING_ENABLED`.

## Backup, restore and rollback

Back up the database separately from credentials. Stop both services before a
restore. Verify the backup with `sqlite3 BACKUP 'PRAGMA integrity_check;'`,
then follow `deploy/restore.sh`. Securely back up `engine.env` and
`credentials.env` separately, without uploading them to the repository.
Retain the previous application release for rollback and do not roll back the
database without assessing migration compatibility.
