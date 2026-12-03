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

stores=(.agentboard/board demo/realrun/board demo/day2/board)
markers=$(find "${stores[@]}" \( -name .relate.lock -o -name .relate.writer -o -name .cypherlite.lock -o -name .cypherlite.writer \) -print)
test -z "$markers"

agentboard why linkshelf/api.py --db demo/day2/board | tee "$scratch/why.txt"
grep -F 'Building on D-b6994e22, D-d21730f7, and D-1298acfa' "$scratch/why.txt"
agentboard status --db .agentboard/board
agentboard status --db demo/realrun/board
agentboard status --db demo/day2/board
agentboard impact linkshelf/store.py --db demo/day2/board
python scripts/verify_demo_claims.py
python scripts/demo.py

# Include ignored process markers in the check for unexpected writes.
test -z "$(git status --porcelain --ignored -- "${stores[@]}")"
