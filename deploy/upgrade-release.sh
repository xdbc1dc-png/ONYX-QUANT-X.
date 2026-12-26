#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root, using sudo." >&2
  exit 1
fi
for tool in git python3 systemctl getent groupadd useradd install mktemp cmp; do
  command -v "$tool" >/dev/null || { echo "Missing command: $tool" >&2; exit 1; }
done

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
STATE="${ONYX_STATE_DIR:-/var/lib/onyx-quantx}"
BACKUPS="${ONYX_BACKUP_DIR:-/var/backups/onyx-quantx}"
LEGACY_DB="${ONYX_LEGACY_DB:-/opt/onyx-quantx/ONYX_QUANT_X_v0.5.0/data/onyx.db}"
UNIT_DIR="${ONYX_UNIT_DIR:-/etc/systemd/system}"
CONFIG_DIR="${ONYX_CONFIG_DIR:-/etc/onyx-quantx}"

for path in "$PREFIX" "$STATE" "$BACKUPS" "$LEGACY_DB" "$UNIT_DIR" "$CONFIG_DIR"; do
  [[ "$path" == /* ]] || { echo "All deployment paths must be absolute" >&2; exit 2; }
done

# Both v0.5 and newer service names must be stopped before touching state.
source "$SCRIPT_DIR/service-control.sh"
stop_onyx_services

if [[ -L "$PREFIX/current" ]]; then
  PREVIOUS="$(readlink -f "$PREFIX/current")"
elif [[ -d "$PREFIX/ONYX_QUANT_X_v0.5.0" ]]; then
  PREVIOUS="$PREFIX/ONYX_QUANT_X_v0.5.0"
else
  echo "Previous release is unavailable" >&2; exit 1
fi
[[ -d "$PREVIOUS" ]] || { echo "Previous release is unavailable" >&2; exit 1; }

SOURCE="$LEGACY_DB"
if [[ -L "$STATE/active" ]]; then
  SOURCE="$STATE/active/onyx.db"
elif [[ -e "$STATE/active" ]]; then
  echo "Unexpected active database path" >&2; exit 1
fi
[[ -f "$SOURCE" && ! -L "$SOURCE" ]] || {
  echo "Existing database is missing; refusing to initialize a replacement" >&2; exit 1;
}

install -d -m 700 "$BACKUPS"
BACKUP_DIR="$(mktemp -d "$BACKUPS/onyx-XXXXXXXX")"
BACKUP="$BACKUP_DIR/onyx.db"
python3 "$SCRIPT_DIR/database.py" backup "$SOURCE" "$BACKUP"
python3 "$SCRIPT_DIR/database.py" verify "$BACKUP"

if ! getent group onyx >/dev/null; then
  groupadd --system onyx
fi
if ! getent passwd onyx >/dev/null; then
  useradd --system --gid onyx --no-create-home --shell /usr/sbin/nologin onyx
fi
if ! getent passwd onyx-dashboard >/dev/null; then
  useradd --system --gid onyx --no-create-home --shell /usr/sbin/nologin onyx-dashboard
fi
account="$(getent passwd onyx)" || { echo "Cannot create onyx user" >&2; exit 1; }
dashboard_account="$(getent passwd onyx-dashboard)" || {
  echo "Cannot create onyx-dashboard user" >&2; exit 1;
}
group="$(getent group onyx)" || { echo "Cannot create onyx group" >&2; exit 1; }
IFS=: read -r user_name _ uid gid _ _ user_shell <<< "$account"
IFS=: read -r dashboard_name _ dashboard_uid dashboard_gid _ _ dashboard_shell <<< "$dashboard_account"
IFS=: read -r group_name _ group_gid _ <<< "$group"
if [[ "$user_name" != onyx || "$group_name" != onyx ||
      "$dashboard_name" != onyx-dashboard ||
      ! "$uid" =~ ^[0-9]+$ || ! "$gid" =~ ^[0-9]+$ ||
      ! "$dashboard_uid" =~ ^[0-9]+$ || ! "$dashboard_gid" =~ ^[0-9]+$ ||
      ! "$group_gid" =~ ^[0-9]+$ ]] ||
   (( uid == 0 || uid >= 1000 || dashboard_uid == 0 || dashboard_uid >= 1000 ||
      uid == dashboard_uid || gid == 0 || gid >= 1000 ||
      gid != group_gid || dashboard_gid != group_gid )) ||
   [[ "$user_shell" != /usr/sbin/nologin && "$user_shell" != /bin/false ]] ||
   [[ "$dashboard_shell" != /usr/sbin/nologin && "$dashboard_shell" != /bin/false ]]; then
  echo "Existing onyx account or group is not a dedicated system identity" >&2
  exit 1
fi
install -d -m 750 -o onyx -g onyx "$STATE" "$STATE/databases"
install -d -m 755 "$PREFIX" "$PREFIX/releases"
install -d -m 700 -o root -g root "$CONFIG_DIR"
if [[ -e "$CONFIG_DIR/credentials.env" || -L "$CONFIG_DIR/credentials.env" ]]; then
  [[ -f "$CONFIG_DIR/credentials.env" && ! -L "$CONFIG_DIR/credentials.env" ]] || {
    echo "Credential environment file must be a regular file" >&2; exit 1;
  }
  [[ "$(stat -c '%u:%a' "$CONFIG_DIR/credentials.env")" == "0:600" ]] || {
    echo "Credential environment file must be root-owned mode 0600" >&2; exit 1;
  }
fi

REV="$1"
REPOSITORY="$2"
git check-ref-format --allow-onelevel "$REV" >/dev/null
RELEASE="$(mktemp -d "$PREFIX/releases/release-XXXXXXXX")"
git clone --quiet --filter=blob:none --no-checkout -- "$REPOSITORY" "$RELEASE/source"
git -C "$RELEASE/source" fetch --quiet --depth 1 origin "$REV"
git -C "$RELEASE/source" checkout --quiet --detach FETCH_HEAD
git -C "$RELEASE/source" rev-parse --verify "HEAD^{commit}" >/dev/null
for file in upgrade-release.sh service-control.sh database.py \
            systemd/onyx-quantx-engine.service systemd/onyx-quantx-dashboard.service; do
  cmp -s "$SCRIPT_DIR/$file" "$RELEASE/source/deploy/$file" || {
    echo "Deployment scripts differ from requested release: $file" >&2; exit 1;
  }
done
python3 -m venv "$RELEASE/source/.venv"
"$RELEASE/source/.venv/bin/python" -m pip install -r "$RELEASE/source/requirements.txt"
"$RELEASE/source/.venv/bin/python" -m pip install --no-deps "$RELEASE/source"
chmod 755 "$RELEASE"
chmod -R a+rX "$RELEASE/source"

DATA_DIR="$(mktemp -d "$STATE/databases/db-XXXXXXXX")"
chmod 770 "$DATA_DIR"
"$RELEASE/source/.venv/bin/python" "$SCRIPT_DIR/database.py" \
  migrate "$BACKUP" "$DATA_DIR/onyx.db"
"$RELEASE/source/.venv/bin/python" "$SCRIPT_DIR/database.py" verify "$DATA_DIR/onyx.db"
chown onyx:onyx "$DATA_DIR" "$DATA_DIR/onyx.db"
chmod 660 "$DATA_DIR/onyx.db"

# Install disarmed units only after successful backup and migration. Never start.
verify_onyx_services_stopped
python3 "$SCRIPT_DIR/database.py" compare "$SOURCE" "$BACKUP"
install -m 644 "$RELEASE/source/deploy/systemd/onyx-quantx-engine.service" \
  "$UNIT_DIR/onyx-quantx-engine.service"
install -m 644 "$RELEASE/source/deploy/systemd/onyx-quantx-dashboard.service" \
  "$UNIT_DIR/onyx-quantx-dashboard.service"
systemctl daemon-reload
for service in "${ONYX_SERVICES[@]}"; do
  load="$(systemctl show "$service" --property=LoadState --value)"
  [[ "$load" == "not-found" ]] || systemctl disable "$service"
done

ln -sfn "$PREVIOUS" "$PREFIX/.previous-new"
mv -Tf "$PREFIX/.previous-new" "$PREFIX/previous"
ln -s "$RELEASE/source" "$PREFIX/.current-new"
mv -Tf "$PREFIX/.current-new" "$PREFIX/current"
ln -s "$DATA_DIR" "$STATE/.active-new"
mv -Tf "$STATE/.active-new" "$STATE/active"
echo "Verified backup: $BACKUP"
echo "Release installed with services stopped; database: $STATE/active/onyx.db"
