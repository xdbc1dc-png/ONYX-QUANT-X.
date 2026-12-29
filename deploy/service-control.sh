#!/usr/bin/env bash

ONYX_SERVICES=(onyx-quantx.service onyx-dashboard.service
               onyx-quantx-demo-check.service
               onyx-quantx-engine.service onyx-quantx-dashboard.service)

# Names of services that were active when capture_onyx_service_state ran.
# restore_onyx_service_state restarts exactly those (and no others) so a
# failed deployment leaves the host as it found it instead of silently
# leaving previously-running services stopped.
ONYX_PREVIOUSLY_ACTIVE_SERVICES=()

capture_onyx_service_state() {
  local service load state
  ONYX_PREVIOUSLY_ACTIVE_SERVICES=()
  for service in "${ONYX_SERVICES[@]}"; do
    load="$(systemctl show "$service" --property=LoadState --value)" || return 1
    case "$load" in
      not-found|masked) continue ;;
      loaded) ;;
      *) echo "Cannot establish service load state: $service ($load)" >&2; return 1 ;;
    esac
    state="$(systemctl show "$service" --property=ActiveState --value)" || return 1
    if [[ "$state" == "active" ]]; then
      ONYX_PREVIOUSLY_ACTIVE_SERVICES+=("$service")
    fi
  done
}

restore_onyx_service_state() {
  local service failed=0
  for service in "${ONYX_PREVIOUSLY_ACTIVE_SERVICES[@]}"; do
    echo "Restoring previously active service: $service" >&2
    systemctl start "$service" || failed=1
  done
  return "$failed"
}

stop_onyx_services() {
  local service load
  for service in "${ONYX_SERVICES[@]}"; do
    load="$(systemctl show "$service" --property=LoadState --value)" || return 1
    case "$load" in
      not-found) continue ;;
      loaded|masked) ;;
      *) echo "Cannot establish service load state: $service ($load)" >&2; return 1 ;;
    esac
    if [[ "$load" == loaded ]]; then
      systemctl stop "$service" || return 1
    fi
  done
  verify_onyx_services_stopped
}

verify_onyx_services_stopped() {
  local service load state pid tasks
  for service in "${ONYX_SERVICES[@]}"; do
    load="$(systemctl show "$service" --property=LoadState --value)" || return 1
    case "$load" in
      not-found) continue ;;
      loaded|masked) ;;
      *) echo "Cannot establish service load state: $service ($load)" >&2; return 1 ;;
    esac
    state="$(systemctl show "$service" --property=ActiveState --value)" || return 1
    pid="$(systemctl show "$service" --property=MainPID --value)" || return 1
    tasks="$(systemctl show "$service" --property=TasksCurrent --value)" || return 1
    # systemd reports TasksCurrent as "[not set]" for units that have no
    # cgroup accounting (e.g. never started on this boot). That is not a
    # running process: accept it only together with inactive + MainPID 0.
    # A numeric task count other than 0, or any live PID, still fails.
    if [[ "$state" == "inactive" && "$pid" == "0" &&
          ( "$tasks" == "0" || "$tasks" == "[not set]" ) ]]; then
      continue
    fi
    {
      echo "Service did not stop cleanly: $service ($state, pid $pid, tasks $tasks)" >&2
      return 1
    }
  done
}
