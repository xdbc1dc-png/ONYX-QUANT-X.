#!/usr/bin/env bash
set -euo pipefail

# Install and upgrade share the same preservation and migration procedure.
exec "$(dirname "$0")/upgrade-release.sh" "$@"
