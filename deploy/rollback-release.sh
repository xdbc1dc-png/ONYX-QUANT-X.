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
CURRENT_LINK="$(readlink "$PREFIX/current")"
PREVIOUS_LINK="$(readlink "$PREFIX/previous")"
replace_link() {
  local pointer="$1" target="$2" temporary="${1}.new.$$"
  rm -f -- "$temporary"
  ln -s -- "$target" "$temporary" || return 1
  mv -Tf -- "$temporary" "$pointer" || {
    rm -f -- "$temporary"
    return 1
  }
}
if ! replace_link "$PREFIX/current" "$PREVIOUS" ||
   ! replace_link "$PREFIX/previous" "$CURRENT"; then
  restore_failed=0
  replace_link "$PREFIX/current" "$CURRENT_LINK" || restore_failed=1
  replace_link "$PREFIX/previous" "$PREVIOUS_LINK" || restore_failed=1
  if (( restore_failed )); then
    echo "Rollback failed and pointer recovery was incomplete; keep services stopped" >&2
  else
    echo "Rollback failed; original release pointers restored" >&2
  fi
  exit 1
fi
echo "Previous source restored; database unchanged and services remain stopped."
echo "Verify schema and service compatibility before manually starting anything."
