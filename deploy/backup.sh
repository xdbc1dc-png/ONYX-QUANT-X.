#!/usr/bin/env bash
set -euo pipefail
umask 077
DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/active/onyx.db}"
BACKUP_DIR="${1:-/var/backups/onyx-quantx}"
install -d -m 700 "$BACKUP_DIR"
DEST_DIR="$(mktemp -d "$BACKUP_DIR/onyx-XXXXXXXX")"
python3 "$(dirname "$0")/database.py" backup "$DB_PATH" "$DEST_DIR/onyx.db"
echo "$DEST_DIR/onyx.db"
