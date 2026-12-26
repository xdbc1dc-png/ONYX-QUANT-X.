#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <git-tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi

PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
DB_PATH="${ONYX_DB_PATH:-/var/lib/onyx-quantx/onyx.db}"
BACKUP_DIR="${ONYX_BACKUP_DIR:-/var/backups/onyx-quantx}"

sudo systemctl stop onyx-quantx-engine.service onyx-quantx-dashboard.service
"$PREFIX/deploy/backup.sh" "$BACKUP_DIR"
"$PREFIX/deploy/install-release.sh" "$1" "$2"
sudo systemctl start onyx-quantx-engine.service onyx-quantx-dashboard.service
