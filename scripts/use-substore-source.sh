#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 || ( $1 != sub && $1 != collection ) ]]; then
  echo "用法: $0 sub|collection 名称" >&2
  exit 1
fi

# Keep the CLI and dashboard on the same serialized apply path.
exec bash "$(dirname "${BASH_SOURCE[0]}")/update-subscription.sh" "$1" "$2"
