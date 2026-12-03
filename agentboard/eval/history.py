"""Pinned first-parent histories and as-of evidence for the coordination replay."""

import subprocess
from itertools import combinations, product
from pathlib import Path

from agentboard.store import Board

# Release tips, independent of clone date. Fetch just enough ancestry for the sample.
REPOS = {
    "pallets/flask": "ab8149664182b662453a563161aa89013c806dc9",
    "encode/httpx": "26d48e0634e6ee9cdc0533996db289ce4b430177",
    "sindresorhus/ky": "f9a9f3889752d033f06335868fc44877fca04953",
}
WIDTH = 8
CONTEXT = 32
WINDOWS = 8
HISTORY = CONTEXT + 2 * WINDOWS * (2 * WIDTH)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def history(repo: Path, slug: str):
    """Use a private clone's index only. No working tree or upstream code execution."""
    repo.mkdir()
    git(repo, "init", "-q")
    tip = REPOS[slug]
    git(repo, "fetch", "-q", "--no-tags", "--depth", str(HISTORY + 1),
        f"https://github.com/{slug}.git", tip)
    shas = git(repo, "rev-list", "--first-parent", "--reverse", f"--max-count={HISTORY + 1}",
               tip).decode().splitlines()
    if len(shas) != HISTORY + 1 or shas[-1] != tip:
        raise ValueError(f"{slug}: incomplete first-parent history")
    commits = []
    for parent, sha in zip(shas, shas[1:]):
        files = git(repo, "diff", "--no-renames", "--name-only", "-z", parent, sha)
        commits.append(dict(parent=parent, sha=sha, files=sorted(p.decode() for p in files.split(b"\0") if p)))
    return commits


def prerequisites(context, tasks):
    """Nearest prior writer per file, also respecting pairs co-changed in >=2 context commits."""
    relevant = {p for t in tasks for p in t["files"]}
    counts = {}
    for commit in context:
        for x, y in combinations(sorted(relevant.intersection(commit["files"])), 2):
            counts[x, y] = counts.get((x, y), 0) + 1
    partners = {p: {p} for p in relevant}
    for (x, y), count in counts.items():
        if count >= 2:
            partners[x].add(y)
            partners[y].add(x)
    last_writer = {}
    edges = []
    for index, task in enumerate(tasks):
        related = {q for p in task["files"] for q in partners[p]}
        edges.extend([prev, index] for prev in sorted({last_writer[q] for q in related if q in last_writer}))
        last_writer.update(dict.fromkeys(task["files"], index))
    return edges


def pair_evidence(board: Board, tasks, confirmation):
    """Store one auditable witness per eligible task pair per outcome; never used for admission."""
    relevant = sorted({p for task in tasks for p in task["files"]})
    verified = {}
    with board._tx(write=False):
        for label, rel in (("File", "IMPORTS"), ("Symbol", "CALLS")):
            rows = board._conn.execute(
                f"MATCH (a:{label})-[r:{rel}]->(b:{label}) "
                "WHERE a.path <> b.path AND a.path IN $paths AND b.path IN $paths "
                "RETURN DISTINCT a.path AS src, b.path AS dst, r.confidence AS confidence "
                "ORDER BY src, dst, confidence", {"paths": relevant})
            for row in rows:
                src, dst, confidence = row["src"], row["dst"], row["confidence"]
                later = next((c["sha"] for c in confirmation if src in c["files"] and dst in c["files"]), None)
                if confidence == "EXTRACTED" or later:
                    key = tuple(sorted((src, dst)))
                    verified.setdefault(key, dict(src=src, dst=dst, relation=rel,
                                                  confidence=confidence, confirmation_sha=later))
    direct, indirect = [], []
    for i, j in combinations(range(len(tasks)), 2):
        left, right = tasks[i]["files"], tasks[j]["files"]
        if shared := sorted(set(left).intersection(right)):
            direct.append(dict(pair=[i, j], file=shared[0]))
        witness = next((verified[key] for a, b in product(left, right)
                        if (key := tuple(sorted((a, b)))) in verified), None)
        if witness:
            indirect.append(dict(pair=[i, j], **witness))
    return dict(direct=direct, indirect=indirect)
