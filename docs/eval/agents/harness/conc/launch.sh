#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
    codex) ;;
    *) echo "Usage: $0 codex" >&2; exit 2 ;;
esac
[[ $# == 1 ]] || exit 2
mkdir -p ../.work
exec 9>../.work/launch.lock
flock -n 9 || { echo "Another live experiment is running" >&2; exit 3; }
exec timeout --kill-after=6s 1044s python -B experiment.py "$1"
