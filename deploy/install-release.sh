#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <git-tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi

for tool in git rsync python3 sudo systemctl; do
  command -v "$tool" >/dev/null || {
    echo "required command not found: $tool" >&2
    exit 1
  }
done

REV="$1"
REPOSITORY="$2"
PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
DB_PATH="${ONYX_DB_PATH:-${ONYX_DB_DIR:-/var/lib/onyx-quantx}/onyx.db}"
DB_DIR="$(dirname "$DB_PATH")"

if [[ "$DB_PATH" != /* ]]; then
  echo "database path must be absolute" >&2
  exit 2
fi

git check-ref-format --allow-onelevel "$REV" >/dev/null
install -d -m 750 -o onyx -g onyx "$PREFIX" "$DB_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
git clone --quiet --filter=blob:none --no-checkout "$REPOSITORY" "$TMP/release"
git -C "$TMP/release" fetch --quiet --depth 1 origin "$REV"
git -C "$TMP/release" checkout --quiet --detach FETCH_HEAD
git -C "$TMP/release" rev-parse --verify "HEAD^{commit}" >/dev/null
sudo rsync -a \
  --exclude '.git' \
  --exclude '.venv' \
  --exclude 'data' \
  "$TMP/release/" "$PREFIX/"
if [[ -L "$PREFIX/.venv" ]]; then
  echo "refusing to replace a symlinked virtual environment" >&2
  exit 1
fi
sudo install -d -o onyx -g onyx -m 750 "$PREFIX/.venv"
sudo -u onyx python3 -m venv --clear "$PREFIX/.venv"
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install --upgrade pip
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install -r "$PREFIX/requirements.txt"
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install --editable "$PREFIX"
sudo -u onyx env ONYX_DB_PATH="$DB_PATH" ONYX_VENV="$PREFIX/.venv" \
  "$PREFIX/deploy/migrate.sh"
sudo install -m 644 "$PREFIX"/deploy/systemd/onyx-quantx-*.service \
  /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable onyx-quantx-engine.service onyx-quantx-dashboard.service
