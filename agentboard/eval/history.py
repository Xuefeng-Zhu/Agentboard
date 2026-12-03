"""Read first-parent Git snapshots without checking out or executing upstream code."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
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


CORPUS = Path(__file__).with_name("corpus")
DEVELOPMENT_REPOS = ("flask", "httpx")
PINS = {
    "more-itertools": "4998a257373f36e91edef7324572ed8df10f39d1",
    "flask": REPOS["pallets/flask"],
    "httpx": REPOS["encode/httpx"],
}
# 40 warm-up decisions followed by two chronological blocks of 40.
WINDOW = 120
BLOCK = 40


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", repo, *args])


def init_repo(repo: Path) -> None:
    repo.mkdir()
    git(repo, "init", "-q")


def first_parent_chain(repo: Path, tip: str, count: int) -> list[str]:
    """Return exactly count commits ending at tip, in chronological order."""
    chain = git(repo, "rev-list", "--first-parent", "--reverse", f"--max-count={count}",
                tip).decode().splitlines()
    if len(chain) != count or chain[-1] != tip:
        raise ValueError(f"{repo.name}: incomplete first-parent history at {tip}")
    return chain


def history(repo: Path, slug: str):
    """Use a private clone's index only. No working tree or upstream code execution."""
    init_repo(repo)
    tip = REPOS[slug]
    git(repo, "fetch", "-q", "--no-tags", "--depth", str(HISTORY + 1),
        f"https://github.com/{slug}.git", tip)
    shas = first_parent_chain(repo, tip, HISTORY + 1)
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


def prepare(repo: Path, name: str) -> list[str]:
    init_repo(repo)
    with (CORPUS / f"{name}.pack").open("rb") as pack:
        subprocess.run(["git", "-C", repo, "index-pack", "--stdin"], stdin=pack,
                       check=True, stdout=subprocess.DEVNULL)
    shutil.copyfile(CORPUS / f"{name}.shallow", repo / ".git/shallow")
    return first_parent_chain(repo, PINS[name], WINDOW + 1)


@dataclass(frozen=True)
class Change:
    sha: str
    message: str
    paths: tuple[str, ...]
    functions: frozenset[str]


@lru_cache(maxsize=256)
def function_bodies(repo: Path, blob: str) -> dict[str, str | None]:
    """Qualified, unambiguous Python functions. Ignore line motion and trivia."""
    if not blob.strip("0"):
        return {}
    try:
        root = ast.parse(git(repo, "cat-file", "blob", blob))
    except (SyntaxError, ValueError):
        return {}
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    found = {}
    duplicate = set()

    def visit(node, prefix):
        if isinstance(node, scopes):
            name = prefix + node.name
            if name in found:
                duplicate.add(name)
            # A nested definition edit is evidence about the inner scope only.
            if not isinstance(node, ast.ClassDef):
                nested = any(isinstance(child, scopes) for stmt in node.body for child in ast.walk(stmt))
                found[name] = None if nested else ast.dump(node)
            prefix = name + "."
        for child in ast.iter_child_nodes(node):
            visit(child, prefix)

    visit(root, "")
    return {name: None if name in duplicate else body for name, body in found.items()}


def changed(repo: Path, parent: str, sha: str, message: str) -> Change:
    raw = git(repo, "diff", "--raw", "--no-abbrev", "--no-renames", "-z", parent, sha)
    parts = raw.split(b"\0")[:-1]
    functions = set()
    paths = []
    for header, path_bytes in zip(parts[::2], parts[1::2], strict=True):
        path = path_bytes.decode()
        paths.append(path)
        if path.endswith(".py"):
            _, _, before, after, _ = header.decode().split()
            old, new = function_bodies(repo, before), function_bodies(repo, after)
            for name in old.keys() | new.keys():
                if (name in old and old[name] is None) or (name in new and new[name] is None):
                    continue
                if old.get(name) != new.get(name):
                    functions.add(f"{path}::{name}")
    return Change(sha, message, tuple(sorted(paths)), frozenset(functions))


def relevant(change: Change, history: list[Change]) -> dict[str, dict]:
    """Positive evidence requires overlap AND a unique SHA mention or edited function."""
    refs = re.findall(r"\b[0-9a-fA-F]{7,40}\b", change.message.lower())
    referenced = set()
    for ref in refs:
        matches = [prior.sha for prior in history if prior.sha.startswith(ref)]
        if len(matches) == 1:
            referenced.add(matches[0])
    labels = {}
    for prior in history:
        shared = sorted(change.functions & prior.functions)
        cited = prior.sha in referenced
        if shared or (cited and set(prior.paths).intersection(change.paths)):
            labels[prior.sha] = {"functions": shared, "referenced": cited}
    return labels
