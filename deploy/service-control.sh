#!/usr/bin/env bash

ONYX_SERVICES=(onyx-quantx.service onyx-dashboard.service
               onyx-quantx-engine.service onyx-quantx-dashboard.service)

stop_onyx_services() {
  local service load
  for service in "${ONYX_SERVICES[@]}"; do
    load="$(systemctl show "$service" --property=LoadState --value)" || return 1
    case "$load" in
      not-found) continue ;;
      loaded|masked) ;;
      *) echo "Cannot establish service load state: $service ($load)" >&2; return 1 ;;
    esac
    systemctl stop "$service" || return 1
  done
  verify_onyx_services_stopped
}

verify_onyx_services_stopped() {
  local service load state pid
  for service in "${ONYX_SERVICES[@]}"; do
    load="$(systemctl show "$service" --property=LoadState --value)" || return 1
    case "$load" in
      not-found) continue ;;
      loaded|masked) ;;
      *) echo "Cannot establish service load state: $service ($load)" >&2; return 1 ;;
    esac
    state="$(systemctl show "$service" --property=ActiveState --value)" || return 1
    pid="$(systemctl show "$service" --property=MainPID --value)" || return 1
    [[ "$state" == "inactive" && "$pid" == "0" ]] || {
      echo "Service did not stop: $service ($state, pid $pid)" >&2; return 1;
    }
  done
}
