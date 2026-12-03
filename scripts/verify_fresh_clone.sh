#!/usr/bin/env bash
# Check the README inspection commands against only the files shipped in HEAD.
set -euo pipefail

repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
scratch=$(mktemp -d /tmp/agentboard-fresh.XXXXXXXX)
trap 'rm -rf "$scratch"' EXIT
git clone --quiet --no-local "$repo" "$scratch/checkout"
cd "$scratch/checkout"
python -m venv "$scratch/venv"
source "$scratch/venv/bin/activate"
python -m pip install -e .

agentboard status --db .agentboard/board
agentboard status --db demo/realrun/board

# Include ignored process markers in the check for unexpected writes.
test -z "$(git status --porcelain --ignored -- .agentboard/board demo/realrun/board)"
