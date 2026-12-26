#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 0 || "$(id -u)" -ne 0 ]]; then
  echo "usage: sudo $0" >&2; exit 2
fi
PREFIX="${ONYX_INSTALL_PREFIX:-/opt/onyx-quantx}"
source "$(dirname "$0")/service-control.sh"
stop_onyx_services
[[ -L "$PREFIX/current" && -L "$PREFIX/previous" ]] || {
  echo "Current or previous release pointer is missing" >&2; exit 1;
}
CURRENT="$(readlink -f "$PREFIX/current")"
PREVIOUS="$(readlink -f "$PREFIX/previous")"
[[ -d "$CURRENT" && -d "$PREVIOUS" ]] || {
  echo "Release directory is missing" >&2; exit 1;
}
ln -s "$PREVIOUS" "$PREFIX/.rollback-new"
mv -Tf "$PREFIX/.rollback-new" "$PREFIX/current"
ln -s "$CURRENT" "$PREFIX/.previous-new"
mv -Tf "$PREFIX/.previous-new" "$PREFIX/previous"
echo "Previous source restored; database unchanged and services remain stopped."
echo "Verify schema and service compatibility before manually starting anything."
