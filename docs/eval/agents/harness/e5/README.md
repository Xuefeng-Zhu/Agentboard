# Rerun the nine E5 coding tasks

Start in the parent harness directory after the [environment setup](../README.md). The runner uses the 9 requests from the exploratory series. It creates a separate checkout per task, rotates the arm order by task, and reuses completed receipts in `.work/e5-results/`. Use `--limit 1` for one new assignment. Live runs cost model calls.

```sh
python -B e5/run_tasks.py --agent codex --model gpt-6.2-sol --arms baseline board --rep 1
python -B e5/run_tasks.py --agent vibe --model zai-glm-5-3-flash --arms baseline board
python -B e5/run_tasks.py --agent vibe --model zai-glm-5-3-flash --profile v3c --arms board
python -B e5/run_tasks.py --agent vibe --model deepseek-v4-1-flash-1017 --profile v3c --arms baseline board --timeout 1000
```

For the full 81-cell sol schedule, prepare Repowise first and use all three arms from the first launch. The original script seeded AgentBoard and Repowise with the same 107 decisions. This version rebuilds the board from the pinned Git history and bundled decision catalog and projects that catalog into Repowise. Email addresses in the catalog were removed. The runner uses the v3c server snapshot with v2/v3 flags disabled for the v1 profile. The original E5 series also changed server code over time. Model outputs and usage will vary.

Use a separate Python environment for Repowise 0.63.0 (pip distribution `repowise==0.63.0`). With its CLI and interpreter available as `repowise` and `$REPOWISE_PYTHON`, prepare its index in a disposable checkout. Keep the server running in that terminal while the MCP arm runs.

```bash
harness="$PWD"
git clone --quiet --no-local "$GRIFFE_SOURCE" .work/repowise-griffe
cd .work/repowise-griffe
git checkout --quiet --detach 27a10245138d47ca4d6fb52eb57e72fa3a4ddfaa
trial_home="$harness/.work/repowise-home"
mkdir -p "$trial_home"
trial_repowise() {
    env HOME="$trial_home" XDG_CONFIG_HOME="$trial_home/.config" XDG_CACHE_HOME="$trial_home/.cache" \
        XDG_DATA_HOME="$trial_home/.local/share" XDG_STATE_HOME="$trial_home/.local/state" \
        REPOWISE_OFFLINE=1 REPOWISE_PRICING_WARM=0 DISABLE_AIOHTTP_TRANSPORT=True repowise "$@"
}
trial_repowise init --yes --no-prose
"$REPOWISE_PYTHON" "$harness/e5/repowise_decisions.py" convert "$PWD"
trial_repowise decision import --format json
"$REPOWISE_PYTHON" "$harness/e5/repowise_decisions.py" verify "$PWD"
trial_repowise mcp "$PWD" --no-workspace --transport streamable-http --host 127.0.0.1 --port 17339
```

In the original harness terminal, with the server running on localhost, execute the three repeats serially.

```bash
for rep in 1 2 3; do
    python -B e5/run_tasks.py --agent codex --model gpt-6.2-sol --arms baseline board repowise --rep "$rep" || break
done
```

`grade.py` applies production changes to a fresh tree and runs the original probes and upstream public tests. Two tests requiring the missing Git-config fixture are deselected in every arm. Each new receipt contains the original grade and decision-first score. Codex receipts also include the original shell metrics. Historical summaries can be regenerated without installing either agent. [Published sol receipts](../../results/e5-sol/) · [Vibe receipts](../../results/e5-vibe/) · [Offline summary calculator](../summary.py)
