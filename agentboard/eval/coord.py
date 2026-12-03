"""Run the coordination backtest with the production Relate scheduler."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from . import history
from .replay import ARMS, new_board, scenario, schedule, score
from .summary import estimates, markdown, summarize_window, window_mean

SEEDS = 8


def write_window(path, case):
    # Keep each paired case on one line, so individual traces are easy to diff.
    metadata = {k: v for k, v in case.items() if k != "runs"}
    rows = [json.dumps(r, separators=(",", ":")) for r in case["runs"]]
    path.write_text(json.dumps(metadata, indent=2)[:-2] + ',\n  "runs": [\n    ' +
                    ",\n    ".join(rows) + "\n  ]\n}\n")


def evaluate(repo, slug, split, fast, out, prefix):
    commits = history.history(repo, slug)
    count = 2 if fast else history.WINDOWS
    offset = 0 if split == "older" else history.WINDOWS
    windows = []
    with new_board() as board:
        for window in range(offset, offset + count):
            base = history.CONTEXT + 2 * history.WIDTH * window
            tasks = commits[base:base + history.WIDTH]
            confirmation = commits[base + history.WIDTH:base + 2 * history.WIDTH]
            context = commits[base - history.CONTEXT:base]
            snapshot = tasks[0]["parent"]
            history.git(repo, "read-tree", snapshot)
            board.index_code(repo=repo)
            evidence = history.pair_evidence(board, tasks, confirmation)
            deps = history.prerequisites(context, tasks)
            runs = []
            for seed_number in range(2 if fast else SEEDS):
                seed = int(snapshot[:8], 16) + seed_number
                priority, durations = scenario(tasks, seed)
                for k in (2, 3, 4):
                    arms = {}
                    for arm in ARMS:
                        trace = schedule(board, arm, tasks, deps, priority, durations, k)
                        arms[arm] = dict(trace=trace, metrics=score(trace, k, deps, evidence))
                    runs.append(dict(seed=seed, k=k, priority=priority, durations=durations, arms=arms))
            case = dict(repo=slug, tip=history.REPOS[slug], split=split, window=window,
                        snapshot=snapshot, tasks=tasks, context=context, confirmation=confirmation,
                        dependencies=deps, evidence=evidence, estimates=summarize_window(runs), runs=runs)
            filename = f"{prefix}-{slug.split('/')[1]}-{window:02}.json"
            write_window(out / filename, case)
            windows.append(window_mean(case))
            print(f"{slug} {split} window {window}: {len(runs)} paired cases", file=sys.stderr, flush=True)
    return windows


def run(args):
    split = args.split
    out = args.output or Path("docs/eval/coord")
    prefix = split + ("-fast" if args.fast else "")
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="agentboard-coord-") as tmp:
        groups = {slug: evaluate(Path(tmp) / slug.split("/")[1], slug, split, args.fast, out, prefix)
                  for slug in history.REPOS}
    report = dict(split=split, fast=args.fast, windows=sum(map(len, groups.values())),
                  seeds=2 if args.fast else SEEDS, agents=[2, 3, 4],
                  repositories={slug: estimates([windows]) for slug, windows in groups.items()},
                  pooled=estimates(list(groups.values())))
    (out / f"{prefix}-summary.json").write_text(json.dumps(report, indent=2) + "\n")
    markdown(report)
    return 0
