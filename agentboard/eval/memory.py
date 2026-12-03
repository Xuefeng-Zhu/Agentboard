"""Walk-forward evaluation against two offline Git histories and fresh Relate boards."""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from statistics import mean

from agentboard.codegraph import LANGUAGES
from agentboard.embeddings import HashEmbedder
from agentboard.eval.history import BLOCK, PINS, WINDOW, Change, changed, git, prepare, relevant
from agentboard.eval.ranking import predict, tokens
from agentboard.store import Board

ARMS = ("full", "vector_only", "no_impact", "no_vector", "grep", "recent", "frequent", "bm25")


def ingest(board, repo, change, author, timestamp):
    git(repo, "read-tree", change.sha)
    code = [path for path in change.paths if Path(path).suffix in LANGUAGES]
    if code:
        board.index_code(paths=code, repo=repo)
    board.record_commit(change.sha, change.message, list(change.paths), source="history", created_at=timestamp)
    subject = change.message.splitlines()[0] if change.message else "(empty commit message)"
    board.log_decision(author, subject, change.message, list(change.paths), decision_id=change.sha)
    # Batch the exact symbol IDs. Deleted definitions can only be represented historically.
    with board._tx():
        board._conn.execute("""
            MATCH (d:Decision {id:$sha}), (c:Commit {sha:$sha})
            SET d.terms=$terms CREATE (d)-[:DOCUMENTS]->(c)
        """, {"sha": change.sha, "terms": sorted(set(tokens(change.message)))})
        board._conn.execute("""
            MATCH (d:Decision {id:$sha})
            UNWIND $ids AS id MATCH (s:Symbol {id:id}) MERGE (d)-[:ABOUT]->(s)
        """, {"sha": change.sha, "ids": sorted(change.functions)})


def replay(repo: Path, name: str, split: str, fast: bool):
    chain = prepare(repo, name)
    start = BLOCK if split == "older" else 2 * BLOCK
    stop = start + (5 if fast else BLOCK)
    history: list[Change] = []
    cases, skips = [], []
    git(repo, "read-tree", chain[0])
    # The clock supplies Git committer times to Board.log_decision.
    now = datetime.fromisoformat(git(repo, "show", "-s", "--format=%cI", chain[0]).decode().strip())
    with Board.open(":memory:", embedder=HashEmbedder(), clock=lambda: now) as board:
        board.index_code(repo=repo)
        for i, (parent, sha) in enumerate(zip(chain, chain[1:])):
            if i >= stop:
                break
            message = git(repo, "show", "-s", "--format=%B", sha).decode().strip()
            arms = None
            if i >= start and message:
                tracked = git(repo, "ls-files", "-z").decode().split("\0")[:-1]
                candidates = set(tracked)
                arms = predict(board, repo, message, history, candidates)
            # Only the message crosses the prediction boundary. Read the target diff afterwards.
            change = changed(repo, parent, sha, message)
            author, timestamp = git(repo, "show", "-s", "--format=%an%x00%cI", sha).decode().strip().split("\0")
            when = datetime.fromisoformat(timestamp)
            if when < now:
                raise ValueError(f"Nonchronological first-parent history at {sha}")
            now = when
            if i >= start:
                if arms is None or not change.paths:
                    skips.append({"sha": sha, "reason": "empty message" if not message else "empty diff"})
                else:
                    cases.append({
                        "sha": sha, "parent": parent, "committed": timestamp, "query": message,
                        "prior_count": i, "parent_file_count": len(candidates),
                        "files": list(change.paths), "absent_in_parent": sorted(set(change.paths) - candidates),
                        "changed_functions": sorted(change.functions), "relevant": relevant(change, history),
                        "rankings": arms,
                    })
            ingest(board, repo, change, author, timestamp)
            history.append(change)
    return {
        "repo": name, "pin": PINS[name], "base": chain[0], "split": split, "fast": fast,
        "warmup": BLOCK, "window": WINDOW, "split_first_parent": chain[start],
        "first_scored_position": start + 1, "attempted": stop - start, "skipped": skips,
        "backend": "relate_vector_index", "embedder": "hash-256",
        "history": [c.sha for c in history], "cases": cases,
    }


def summarize(cases):
    summary = {}
    for target, label_key in [("files", "files"), ("decisions", "relevant")]:
        result = {}
        for arm in ARMS:
            hits5, hits10, recalls, reciprocals = [], [], [], []
            for case in cases:
                truth = set(case[label_key])
                if not truth:
                    continue
                ranking = case["rankings"][arm][target]
                found = len(truth.intersection(ranking[:5]))
                hits5.append(int(found > 0))
                hits10.append(int(bool(truth.intersection(ranking[:10]))))
                recalls.append(found / len(truth))
                first = next((r for r, item in enumerate(ranking, 1) if item in truth), None)
                reciprocals.append(1 / first if first else 0)
            mrr = mean(reciprocals) if reciprocals else None
            result[arm] = {
                "cases": len(recalls), "hits5": sum(hits5), "hits10": sum(hits10),
                "hit5": mean(hits5) if hits5 else None, "hit10": mean(hits10) if hits10 else None,
                "recall5": mean(recalls) if recalls else None, "mrr": mrr,
                "inverse_mrr": 1 / mrr if mrr else None,
            }
        summary[target] = result
    return summary


def publish(report, path):
    # Share vocabulary across cases, preserving every rank and the full Git IDs.
    paths = sorted({p for c in report["cases"] for arm in c["rankings"].values() for p in arm["files"]})
    file_id = {p: i for i, p in enumerate(paths)}
    decision_id = {sha: i for i, sha in enumerate(report["history"])}
    encoded = []
    for case in report["cases"]:
        rankings = {arm: {"files": [file_id[p] for p in r["files"]],
                          "decisions": [decision_id[s] for s in r["decisions"]]}
                    for arm, r in case["rankings"].items()}
        encoded.append(dict(case, rankings=rankings))
    data = dict(report, file_dictionary=paths, cases=encoded)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def table(summary, target):
    print("| Arm | Cases | Hit@5 | Hit@10 | Recall@5 | MRR | 1/MRR |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for arm, row in summary[target].items():
        nums = []
        for key in ("hit5", "hit10", "recall5", "mrr", "inverse_mrr"):
            val = row[key]
            fmt = ".1%" if key in ("hit5", "hit10", "recall5") else ".3f"
            nums.append(format(val, fmt) if val is not None else "—")
        print(f"| {arm} | {row['cases']} | " + " | ".join(nums) + " |")


def run(args):
    names = ["flask"] if args.fast else list(PINS)
    output = args.output or Path("docs/eval/memory")
    if args.output is None and (args.fast or args.split != "newer"):
        output = output / (args.split + ("-fast" if args.fast else ""))
    output.mkdir(parents=True, exist_ok=True)
    pooled = []
    summaries = {}
    with tempfile.TemporaryDirectory(prefix="agentboard-memory-") as temp:
        for name in names:
            print(f"Replaying {name} ({args.split})", file=sys.stderr, flush=True)
            report = replay(Path(temp) / name, name, args.split, args.fast)
            summaries[name] = summarize(report["cases"])
            publish(report, output / f"{name}.json")
            pooled.extend(report["cases"])
    summaries["pooled"] = summarize(pooled)
    (output / "summary.json").write_text(json.dumps(summaries, indent=2) + "\n")
    for name, summary in summaries.items():
        for target in ("files", "decisions"):
            print(f"\n{name} · {target}\n")
            table(summary, target)
    return 0
