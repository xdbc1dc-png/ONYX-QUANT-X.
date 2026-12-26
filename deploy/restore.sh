#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 /path/to/onyx-backup.db" >&2
  exit 2
fi

DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/onyx.db}"
BACKUP="$1"

test -f "$BACKUP"
sqlite3 "$BACKUP" "PRAGMA integrity_check;" | grep -Fx "ok"
install -d -m 750 "$(dirname "$DB_PATH")"
install -m 600 "$BACKUP" "$DB_PATH.restore"
mv -f "$DB_PATH.restore" "$DB_PATH"
chown onyx:onyx "$DB_PATH"
echo "Restored verified backup to $DB_PATH"
