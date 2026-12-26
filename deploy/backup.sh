#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/onyx.db}"
BACKUP_DIR="${1:-/var/backups/onyx-quantx}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

install -d -m 700 "$BACKUP_DIR"
sqlite3 "$DB_PATH" ".backup '$BACKUP_DIR/onyx-$STAMP.db'"
sqlite3 "$BACKUP_DIR/onyx-$STAMP.db" "PRAGMA integrity_check;" | grep -Fx "ok"
chmod 600 "$BACKUP_DIR/onyx-$STAMP.db"
echo "$BACKUP_DIR/onyx-$STAMP.db"
