"""Read first-parent Git snapshots without checking out or executing upstream code."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CORPUS = Path(__file__).with_name("corpus")
DEVELOPMENT_REPOS = ("flask", "httpx")
PINS = {
    "more-itertools": "4998a257373f36e91edef7324572ed8df10f39d1",
    "flask": "ab8149664182b662453a563161aa89013c806dc9",
    "httpx": "26d48e0634e6ee9cdc0533996db289ce4b430177",
}
# 40 warm-up decisions followed by two chronological blocks of 40.
WINDOW = 120
BLOCK = 40


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", repo, *args], stderr=subprocess.PIPE)


def prepare(repo: Path, name: str) -> list[str]:
    repo.mkdir()
    git(repo, "init", "-q")
    with (CORPUS / f"{name}.pack").open("rb") as pack:
        subprocess.run(["git", "-C", repo, "index-pack", "--stdin"], stdin=pack,
                       check=True, stdout=subprocess.DEVNULL)
    shutil.copyfile(CORPUS / f"{name}.shallow", repo / ".git/shallow")
    chain = git(repo, "rev-list", "--first-parent", f"--max-count={WINDOW + 1}",
                PINS[name]).decode().splitlines()[::-1]
    if len(chain) != WINDOW + 1:
        raise ValueError(f"Incomplete history for {name}")
    return chain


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
