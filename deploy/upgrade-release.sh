#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <git-tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi

for tool in sudo sqlite3 systemctl tail grep; do
  command -v "$tool" >/dev/null || {
    echo "required command not found: $tool" >&2
    exit 1
  }
done

PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/onyx.db}"
BACKUP_DIR="${ONYX_BACKUP_DIR:-/var/backups/onyx-quantx}"

if [[ "$DB_PATH" != /* ]]; then
  echo "database path must be absolute" >&2
  exit 2
fi

sudo systemctl stop onyx-quantx-engine.service onyx-quantx-dashboard.service
BACKUP_PATH="$(sudo env ONYX_DB_PATH="$DB_PATH" \
  "$PREFIX/deploy/backup.sh" "$BACKUP_DIR" | tail -n 1)"
test -s "$BACKUP_PATH"
sudo env ONYX_DB_PATH="$DB_PATH" \
  "$PREFIX/deploy/install-release.sh" "$1" "$2"
sqlite3 "$DB_PATH" "PRAGMA integrity_check;" | grep -Fx "ok"
sudo systemctl start onyx-quantx-engine.service onyx-quantx-dashboard.service
sudo systemctl is-active --quiet onyx-quantx-engine.service
sudo systemctl is-active --quiet onyx-quantx-dashboard.service
