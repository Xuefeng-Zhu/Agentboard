#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
    codex|codexluna|vibeglm) ;;
    *) echo "Usage: $0 codex|codexluna|vibeglm" >&2; exit 2 ;;
esac
[[ $# == 1 ]] || exit 2
mkdir -p .work
exec 9>.work/launch.lock
flock -n 9 || { echo "Another live experiment is running" >&2; exit 3; }
case ",${HANDOFF_ARMS:-}," in
    *,real_md,*|*,real_board,*) limit=1044s ;;
    *) limit=1080s ;;
esac
exec timeout --kill-after=6s "$limit" python -B run.py "$1"
