#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $# -ne 2 || "$1" != "--confirm-restore" || "$(id -u)" -ne 0 ]]; then
  echo "usage: sudo $0 --confirm-restore <verified-backup.db>" >&2
  exit 2
fi
STATE="${ONYX_STATE_DIR:-/var/lib/onyx-quantx}"
source "$(dirname "$0")/service-control.sh"
stop_onyx_services
[[ -L "$STATE/active" ]] || { echo "Active database missing" >&2; exit 1; }
# Preserve the current database before a deliberate restore.
ONYX_DB_PATH="$STATE/active/onyx.db" \
  "$(dirname "$0")/backup.sh" "${ONYX_BACKUP_DIR:-/var/backups/onyx-quantx}"
DATA_DIR="$(mktemp -d "$STATE/databases/restore-XXXXXXXX")"
python3 "$(dirname "$0")/database.py" backup "$2" "$DATA_DIR/onyx.db"
chown onyx:onyx "$DATA_DIR" "$DATA_DIR/onyx.db"
chmod 770 "$DATA_DIR"
chmod 660 "$DATA_DIR/onyx.db"
verify_onyx_services_stopped
ln -s "$DATA_DIR" "$STATE/.restore-new"
mv -Tf "$STATE/.restore-new" "$STATE/active"
echo "Explicit restore complete; prior database retained and services stopped."
