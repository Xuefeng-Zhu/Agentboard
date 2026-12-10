# Rerun the live agent experiments

To inspect the published results, use Python’s standard library from the repository root. This reads one row per assignment, pair or triple and prints the same JSON as its neighboring `summary.json`.

```sh
python docs/eval/agents/harness/summary.py docs/eval/agents/results/concurrent-3/runs.json
```

## Prepare a live run

Use Linux, Bash, Git, Python 3.12+, GNU `timeout` and `flock`. Live runs cost model calls. They use CLI auto-approval with local filesystem access. Use a disposable machine or container with the intended model account. Put the authenticated Codex CLI or Mistral Vibe on PATH. The runner creates a fresh client home for each assignment and uses the caller’s normal Codex login or provider environment variable. The historical environment reports codex-cli 0.171.0 and Vibe 3.1.4.

From the repository root, create the harness and Griffe environments. The checkout needs the pinned commit and its history. An existing local clone can supply `GRIFFE_SOURCE` instead of the fetch below. `GRIFFE_PYTHON` points to a separate interpreter with both Griffe packages and their test dependencies. This keeps upstream pytest plugins separate from the AgentBoard installation.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cd docs/eval/agents/harness
mkdir -p .work
export GRIFFE_SOURCE="$PWD/.work/griffe"
git init -q "$GRIFFE_SOURCE"
cutoff=27a10245138d47ca4d6fb52eb57e72fa3a4ddfaa
git -C "$GRIFFE_SOURCE" fetch --no-tags https://github.com/mkdocstrings/griffe.git "$cutoff"
git -C "$GRIFFE_SOURCE" checkout -q --detach "$cutoff"
python -m venv .work/griffe-venv
export GRIFFE_PYTHON="$PWD/.work/griffe-venv/bin/python"
"$GRIFFE_PYTHON" -m pip install pytest pytest-cov jsonschema inline-snapshot 'mkdocstrings[python]' colorama
"$GRIFFE_PYTHON" -m pip install --no-deps -e "$GRIFFE_SOURCE/packages/griffelib" -e "$GRIFFE_SOURCE/packages/griffecli"
```

## Launch and resume

Run each command from this harness directory. Each invocation attempts the next uncompleted cell in that schedule. Repeat it until the expected number of receipts is present. Repeating a completed schedule skips validated receipts. Real-A runs may checkpoint A and finish B on the next launch. Each client has up to 600 seconds. The launchers share a local lock.

| Schedule | Command | Receipts |
|---|---|---:|
| Simulated A, sol B | `./launch.sh codex` | 18 |
| Simulated A, GLM B | `./launch.sh vibeglm` | 18 |
| GLM with a hint | `HANDOFF_ARMS=board_hint ./launch.sh vibeglm` | 6 |
| 30 decisions | `HANDOFF_ARMS=decisions_md_many,board_many ./launch.sh codex` | 12 |
| Real A and B, sol | `HANDOFF_ARMS=real_md,real_board ./launch.sh codex` | 12 |
| Real A and B, luna | `HANDOFF_ARMS=real_md,real_board ./launch.sh codexluna` | 12 |
| Two concurrent sol agents | `./conc/launch.sh codex` | 18 pairs |
| Three concurrent sol agents | `./conc3/launch.sh codex` | 30 triples |

The historical schedule and timeouts are in the runners. Raw outputs from new runs stay in ignored local `logs/`, `results/` and `.work/` directories under the harness. For new receipts, run `python summarize.py`, `python conc/summarize.py` or `python conc3/summarize.py`. The compact published receipts live separately in [results](../results/). [E5 coding tasks](e5/README.md)

## Check the harness without a model account

With the two Python environments above, these commands exercise the actual scenario patches, boundary probes, local MCP tools and Git merges. The concurrent verifiers replace the clients with scripted workers and include late reads, fallback starts and conflicting branches.

```sh
python -B verify_handoff.py
python -B conc/verify_conc.py
python -B conc3/verify_conc3.py
```

The server uses the historical v3c tool implementation with this repository’s AgentBoard store and code index. The scenario files and prompts are copied from the experiments. Synthetic Git identities replace the original email-form placeholders, so newly created commit IDs can differ from the archived receipts. Model sampling, service versions, timing and dependency versions can change outcomes.
