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
for tool in git python3 systemctl getent groupadd useradd install mktemp cmp \
            stat readlink chmod chown mv rm; do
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

# Remember which services were running so an aborted deployment can put
# them back instead of leaving the host silently stopped. The trap is
# disarmed only after pointer activation succeeds; on success the new
# release is deliberately left installed-but-stopped (see end of script).
DEPLOYMENT_COMPLETE=false
restore_services_on_abort() {
  local status=$?
  trap - EXIT
  if [[ "$DEPLOYMENT_COMPLETE" != true && "$status" -ne 0 ]]; then
    echo "Deployment aborted (exit $status); restoring previously active services" >&2
    if ! restore_onyx_service_state; then
      echo "WARNING: could not restore all previously active services; inspect manually" >&2
    fi
  fi
  exit "$status"
}
trap restore_services_on_abort EXIT
capture_onyx_service_state
stop_onyx_services

if [[ -L "$PREFIX/current" ]]; then
  PREVIOUS="$(readlink -f "$PREFIX/current")"
elif [[ -d "$PREFIX/ONYX_QUANT_X_v0.5.0" ]]; then
  PREVIOUS="$PREFIX/ONYX_QUANT_X_v0.5.0"
else
  echo "Previous release is unavailable" >&2; exit 1
fi
[[ -d "$PREVIOUS" ]] || { echo "Previous release is unavailable" >&2; exit 1; }

for pointer in "$PREFIX/current" "$PREFIX/previous" "$STATE/active"; do
  if [[ ( -e "$pointer" || -L "$pointer" ) && ! -L "$pointer" ]]; then
    echo "Release/database pointer must be a symlink: $pointer" >&2
    exit 1
  fi
done

DEMO_CHECK_UNIT="$UNIT_DIR/onyx-quantx-demo-check.service"
DEMO_CHECK_LOAD="$(systemctl show onyx-quantx-demo-check.service --property=LoadState --value)"
if [[ -e "$DEMO_CHECK_UNIT" || -L "$DEMO_CHECK_UNIT" ]]; then
  if [[ "$DEMO_CHECK_LOAD" != masked ]]; then
    LEGACY_DEMO_CHECK="$PREVIOUS/deploy/systemd/onyx-quantx-demo-check.service"
    [[ -f "$LEGACY_DEMO_CHECK" && -f "$DEMO_CHECK_UNIT" ]] &&
      cmp -s "$LEGACY_DEMO_CHECK" "$DEMO_CHECK_UNIT" || {
        echo "Unexpected demo-check unit; inspect it before upgrading" >&2; exit 1;
      }
  fi
fi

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
install -d -m 750 -o root -g onyx "$STATE" "$STATE/databases"
install -d -m 755 -o root -g root "$PREFIX" "$PREFIX/releases"
install -d -m 700 -o root -g root "$CONFIG_DIR"
for env_file in "$CONFIG_DIR/credentials.env" "$CONFIG_DIR/dashboard.env"; do
  if [[ -e "$env_file" || -L "$env_file" ]]; then
    [[ -f "$env_file" && ! -L "$env_file" ]] || {
      echo "Environment file must be a regular file: $env_file" >&2; exit 1;
    }
    [[ "$(stat -c '%u:%a' "$env_file")" == "0:600" ]] || {
      echo "Environment file must be root-owned mode 0600: $env_file" >&2; exit 1;
    }
  fi
done

REV="$1"
REPOSITORY="$2"
git check-ref-format --allow-onelevel "$REV" >/dev/null
RELEASE="$(mktemp -d "$PREFIX/releases/release-XXXXXXXX")"
git clone --quiet --filter=blob:none --no-checkout -- "$REPOSITORY" "$RELEASE/source"
git -C "$RELEASE/source" fetch --quiet --depth 1 origin "$REV"
git -C "$RELEASE/source" checkout --quiet --detach FETCH_HEAD
git -C "$RELEASE/source" rev-parse --verify "HEAD^{commit}" >/dev/null
for file in upgrade-release.sh service-control.sh database.py \
            engine-preflight.sh dashboard-preflight.sh \
            systemd/onyx-quantx-engine.service \
            systemd/onyx-quantx-engine-demo.service \
            systemd/onyx-quantx-dashboard.service; do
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
# This deployment targets the BingX VST demo engine, so the DEMO unit is
# installed as onyx-quantx-engine.service. Installing the PAPER-forcing
# unit here would silently leave the wrong mode configured (the old
# runbook's manual copy step). The PAPER unit stays in the repo for
# reference/rollback review but is not installed by this procedure.
verify_onyx_services_stopped
python3 "$SCRIPT_DIR/database.py" compare "$SOURCE" "$BACKUP"
install -m 644 "$RELEASE/source/deploy/systemd/onyx-quantx-engine-demo.service" \
  "$UNIT_DIR/onyx-quantx-engine.service"
install -m 644 "$RELEASE/source/deploy/systemd/onyx-quantx-dashboard.service" \
  "$UNIT_DIR/onyx-quantx-dashboard.service"
systemctl daemon-reload
for service in "${ONYX_SERVICES[@]}"; do
  load="$(systemctl show "$service" --property=LoadState --value)"
  case "$load" in
    not-found|masked) ;;
    loaded) systemctl disable "$service" ;;
    *) echo "Cannot disable unit in load state $load: $service" >&2; exit 1 ;;
  esac
done
DEMO_CHECK_LOAD="$(systemctl show onyx-quantx-demo-check.service --property=LoadState --value)"
if [[ "$DEMO_CHECK_LOAD" == loaded ]]; then
  rm -f -- "$DEMO_CHECK_UNIT"
  systemctl daemon-reload
  systemctl mask --force onyx-quantx-demo-check.service
fi

replace_link() {
  local pointer="$1" target="$2" temporary="${1}.new.$$"
  rm -f -- "$temporary"
  ln -s -- "$target" "$temporary" || return 1
  mv -Tf -- "$temporary" "$pointer" || {
    rm -f -- "$temporary"
    return 1
  }
}
restore_link() {
  local pointer="$1" had_pointer="$2" target="$3"
  if [[ "$had_pointer" == true ]]; then
    replace_link "$pointer" "$target"
  else
    rm -f -- "$pointer" "$pointer.new.$$"
  fi
}

HAD_CURRENT=false
HAD_PREVIOUS=false
HAD_ACTIVE=false
[[ ! -L "$PREFIX/current" ]] || { HAD_CURRENT=true; ORIGINAL_CURRENT="$(readlink "$PREFIX/current")"; }
[[ ! -L "$PREFIX/previous" ]] || { HAD_PREVIOUS=true; ORIGINAL_PREVIOUS="$(readlink "$PREFIX/previous")"; }
[[ ! -L "$STATE/active" ]] || { HAD_ACTIVE=true; ORIGINAL_ACTIVE="$(readlink "$STATE/active")"; }

if ! replace_link "$PREFIX/previous" "$PREVIOUS"; then
  if ! restore_link "$PREFIX/previous" "$HAD_PREVIOUS" "${ORIGINAL_PREVIOUS:-}"; then
    echo "Cannot prepare or restore previous release pointer" >&2
  else
    echo "Cannot prepare previous release pointer" >&2
  fi
  exit 1
fi
if ! replace_link "$PREFIX/current" "$RELEASE/source" ||
   ! replace_link "$STATE/active" "$DATA_DIR"; then
  restore_failed=0
  restore_link "$STATE/active" "$HAD_ACTIVE" "${ORIGINAL_ACTIVE:-}" || restore_failed=1
  restore_link "$PREFIX/current" "$HAD_CURRENT" "${ORIGINAL_CURRENT:-}" || restore_failed=1
  restore_link "$PREFIX/previous" "$HAD_PREVIOUS" "${ORIGINAL_PREVIOUS:-}" || restore_failed=1
  if (( restore_failed )); then
    echo "Pointer activation failed and automatic pointer recovery was incomplete; keep services stopped" >&2
  else
    echo "Pointer activation failed; original release and database pointers restored" >&2
  fi
  exit 1
fi
DEPLOYMENT_COMPLETE=true
echo "Verified backup: $BACKUP"
echo "Release installed with services stopped; database: $STATE/active/onyx.db"
echo "Installed DEMO/VST engine unit as onyx-quantx-engine.service (LIVE_TRADING_ENABLED=false)"
