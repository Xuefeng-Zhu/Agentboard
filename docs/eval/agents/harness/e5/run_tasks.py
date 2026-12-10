"""Run one E5 series against the nine Griffe requests, resuming from local receipts."""
import argparse
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agentboard.hooks import _git_commits, import_git_history
from agentboard.store import Board
import client
from grade import grade
from live import save, server, tool_calls
from metrics import rescore, shell_metrics
from runtime import CACHE, CUTOFF, SRC, checkout, git, prompt
from transport import repowise


def prepare_seed():
    seed = CACHE / "e5-seed"
    if seed.exists():
        return seed
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        stage = Path(tmp) / "seed"
        stage.mkdir()
        repo = stage / "repo"
        checkout(repo)
        commits = (_git_commits(repo, 100000, "--no-merges")
                   + _git_commits(repo, 100000, "--merges", "--diff-merges=first-parent"))
        by_sha = {c["sha"]: c for c in commits}
        stamp = datetime.fromisoformat(by_sha[CUTOFF]["timestamp"])
        with Board.open(stage / "board", clock=lambda: stamp) as board:
            import_git_history(board, repo, 500, 30)
            board.index_code(repo=repo)
            recorded = set()
            for decision in json.loads((HERE / "decisions.json").read_text()):
                c = by_sha[decision["sha"]]
                if c["sha"] not in recorded:
                    board.record_commit(c["sha"], c["message"], c["files"], source="history",
                                        created_at=c["timestamp"])
                    recorded.add(c["sha"])
                stamp = datetime.fromisoformat(decision["timestamp"])
                board.log_decision(decision["author"], decision["summary"], decision["rationale"],
                                   decision["paths"], decision_id=decision["id"], about_commit=c["sha"])
            board.flush()
        stage.rename(seed)
    return seed


def run_cell(args, task, arm, path):
    logs = path.parent / "logs" / path.stem
    logs.mkdir(parents=True, exist_ok=True)
    calls, discovery = [], []
    with tempfile.TemporaryDirectory(prefix="griffe-e5-") as work:
        tmp = Path(work)
        repo = tmp / "checkout"
        checkout(repo)
        manager = contextlib.nullcontext(None)
        if arm == "board":
            seed = prepare_seed()
            manager = server(tmp, seed / "repo", seed, [])
        elif arm == "repowise":
            manager = repowise(calls, discovery)
        with manager as url:
            row = client.launch(args.agent, tmp, repo, url, prompt(task, arm), logs)
        if arm == "board":
            calls = tool_calls(tmp)
        git(repo, "add", "-A")
        row["source_patch"] = git(repo, "diff", "--cached", "--binary", CUTOFF, "--", *SRC).decode()
        flag = repo / "FLAG.md"
        row["flag_file"] = flag.read_text(errors="replace") if flag.is_file() and not flag.is_symlink() else ""
        verdict = grade(task, row)
    metrics = shell_metrics(logs / "stdout") if args.agent == "codex" else {}
    score = rescore(verdict["feature"]["ok"], verdict["boundary"]["ok"], verdict["public"], verdict["flag"])
    save(path, dict(task=task["id"], arm=arm, agent=args.agent, model=args.model, profile=args.profile,
                    rep=args.rep, base=CUTOFF, tokens=row["tokens"], mcp_calls=calls,
                    exit_code=row["exit_code"], seconds=row["seconds"], decision_first_score=score, **metrics, **verdict))
    print(path.name, verdict["score"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=["codex", "vibe"], required=True)
    parser.add_argument("--model", required=True, choices=[
        "gpt-6.2-sol", "zai-glm-5-3-flash", "deepseek-v4-1-flash-1017"])
    parser.add_argument("--profile", choices=["v1", "v3c"], default="v1")
    parser.add_argument("--arms", nargs="+", choices=["baseline", "board", "repowise"], required=True)
    parser.add_argument("--rep", type=int, choices=[1, 2, 3], default=1)
    parser.add_argument("--limit", type=int, help="maximum new cells during this launch")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if (args.agent == "codex") != (args.model == "gpt-6.2-sol"):
        parser.error("Select gpt-6.2-sol for Codex or a flash model for Vibe")
    if len(set(args.arms)) != len(args.arms):
        parser.error("Each arm must appear once")
    os.environ.update(AGENTBOARD_TOOL_PROFILE="read", AGENTBOARD_V2=str(int(args.profile == "v3c")),
                      AGENTBOARD_V3=str(int(args.profile == "v3c")), NO_PROXY="127.0.0.1,localhost")
    os.environ["E5_CODEX_MODEL" if args.agent == "codex" else "E5_VIBE_MODEL"] = args.model
    client.TIMEOUT = args.timeout
    out = CACHE / "e5-results" / f"{args.agent}-{args.model}-{args.profile}-r{args.rep}"
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for index, task in enumerate(json.loads((HERE / "tasks.json").read_text())):
        # Mirror the exploratory runner's task-index rotation, including for two arms.
        shift = index % 3
        for arm in args.arms[shift:] + args.arms[:shift]:
            path = out / f"{task['id']}--{arm}.json"
            if path.exists():
                continue
            if args.limit is not None and count >= args.limit:
                return
            run_cell(args, task, arm, path)
            count += 1


if __name__ == "__main__":
    main()
