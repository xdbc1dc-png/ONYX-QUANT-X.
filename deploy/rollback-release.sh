#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <previous-git-tag-or-commit> <owner-repository-url>" >&2
  exit 2
fi

"$(dirname "$0")/upgrade-release.sh" "$1" "$2"
