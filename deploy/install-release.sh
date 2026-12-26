#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <git-tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi

REV="$1"
REPOSITORY="$2"
PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
DB_DIR="${ONYX_DB_DIR:-/var/lib/onyx-quantx}"

git check-ref-format --allow-onelevel "$REV" >/dev/null
install -d -m 750 -o onyx -g onyx "$PREFIX" "$DB_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
git clone --quiet --filter=blob:none --no-checkout "$REPOSITORY" "$TMP/release"
git -C "$TMP/release" fetch --quiet --depth 1 origin "$REV"
git -C "$TMP/release" checkout --quiet --detach FETCH_HEAD
git -C "$TMP/release" rev-parse --verify "HEAD^{commit}" >/dev/null
sudo rsync -a --delete \
  --exclude '.git' \
  --exclude '.venv' \
  --exclude 'data' \
  "$TMP/release/" "$PREFIX/"
sudo install -d -o onyx -g onyx -m 750 "$PREFIX/.venv"
sudo -u onyx python3 -m venv "$PREFIX/.venv"
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install --upgrade pip
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install -r "$PREFIX/requirements.txt"
sudo -u onyx "$PREFIX/.venv/bin/python" -m pip install --editable "$PREFIX"
sudo ONYX_DB_PATH="$DB_DIR/onyx.db" ONYX_VENV="$PREFIX/.venv" "$PREFIX/deploy/migrate.sh"
