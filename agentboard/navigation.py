"""Find source declarations and rank edit locations using the board's code graph."""

from __future__ import annotations

import math
import re
import subprocess
import tokenize
from collections import defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any

from agentboard import codegraph
from agentboard.store import Board, _file_path

ANCHOR_LIMIT = 4


def _source_file(repo_root: Path, path: str) -> Path:
    file = (repo_root / _file_path(path)).resolve()
    if not file.is_relative_to(repo_root):
        raise ValueError("Expected a file within the repository")
    return file


def _symbol_ranges(rows: list[dict], file_length: int) -> dict[str, str]:
    """Close nested declarations at the next same-or-shallower declaration."""
    ranges = {}
    following = []
    for row in reversed(rows):
        sid, start = row["id"], row["line"]
        depth = sid[len(row["path"]) + 2:].count(".")
        while following and following[-1][0] > depth:
            following.pop()
        end = following[-1][1] - 1 if following else file_length
        ranges[sid] = f"{start}-{max(start, end)}"
        following.append((depth, start))
    return ranges


def outline(board: Board, repo_root: Path, path: str) -> dict:
    path = _file_path(path)
    rows = board._conn.execute("""
        MATCH (f:File {path:$path})-[:DEFINES]->(s:Symbol)
        RETURN s.id AS id, s.path AS path, s.kind AS kind, s.line AS line ORDER BY line, id
    """, {"path": path}).data()
    blob = _source_file(repo_root, path).read_bytes()
    lang = codegraph.LANGUAGES.get(Path(path).suffix)
    source = "graph" if rows else "parse"
    if not rows:
        if lang == "python":
            parsed = codegraph.Source(path)
            codegraph._parse_ast(parsed, blob)
        else:
            parsed = codegraph.parse(path, lang, blob) if lang else None
        if parsed:
            rows = sorted(({"id": d.id, "path": path, "line": d.line, "kind": d.kind} for d in parsed.symbols.values()),
                          key=lambda row: (row["line"], row["id"]))
    encoding = tokenize.detect_encoding(BytesIO(blob).readline)[0] if lang == "python" else "utf-8"
    lines = blob.splitlines()
    ranges = _symbol_ranges(rows, len(lines))
    symbols = []
    for row in rows:
        sid, line = row["id"], row["line"]
        symbols.append({"symbol": sid[len(path) + 2:], "kind": row["kind"], "lines": ranges[sid],
                        "signature": lines[line - 1].decode(encoding).strip()[:120] if 1 <= line <= len(lines) else ""})
    return {"path": path, "source": source, "symbols": symbols}


def _words(text: str) -> set[str]:
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return set(re.findall(r"[^\W_]+", split.casefold()))


def _lexical_scores(rows, terms, task):
    identifiers = re.findall(r"\w+(?:\.\w+)*", task)
    folded = {identifier.casefold() for identifier in identifiers}
    components = [identifier.split(".") for identifier in identifiers]
    tokens = {part for parts in components for part in parts}
    pairs = {(owner, member) for parts in components for owner, member in zip(parts, parts[1:])}
    owners = {owner for owner, _ in pairs}
    classes = {r["id"]: r["name"] for r in rows if r["kind"] == "class"}
    # A module-qualified API can also be new. An exact namespace is a useful
    # lexical hint for sibling declarations when it narrows the search to few files.
    paths = {r["path"] for r in rows}
    namespaces = {path: owners.intersection(Path(path).with_suffix("").parts) for path in paths}
    frequency = defaultdict(int)
    for names in namespaces.values():
        for name in names:
            frequency[name] += 1
    scores, reasons = {}, {}
    decision_eligible = set()
    for row in rows:
        sid, path, name = row["id"], row["path"], row["name"]
        symbol = sid[len(path) + 2:]
        parent = symbol.rpartition(".")[0]
        name_hits = terms & _words(name)
        owner_hits = terms & _words(parent)
        matched = name_hits | owner_hits | (terms & _words(path))
        if not matched:
            continue
        score = 3 * len(name_hits) + len(owner_hits) + 2 * len(matched)
        if symbol.casefold() in folded or name.casefold() in folded:
            score += 2
        if Path(path).name.casefold() in folded:
            score += 5
        owner = classes.get(f"{path}::{parent}")
        if name_hits or (owner and terms.intersection(_words(owner))):
            decision_eligible.add(sid)
        if (owner, name) in pairs:
            score += 64
            reasons[sid] = f"matched {owner}.{name}"
        elif row["kind"] == "class" and name in owners:
            score += 40
            reasons[sid] = f"owner {name}"
        elif owner in owners and name in {"__init__", "as_dict"}:
            score += 28
            reasons[sid] = f"member of {owner}"
        elif row["kind"] == "class" and name[:1].isupper() and name in tokens:
            score += 20
            reasons[sid] = f"matched {name}"
        elif not parent and not name.startswith("_") and namespaces[path]:
            namespace = min(namespaces[path], key=lambda n: (frequency[n], n))
            count = frequency[namespace]
            # Positive probabilistic IDF: ubiquitous package names carry no extra evidence.
            if count < len(paths) / 2:
                score += min(24, 5 * math.log2((len(paths) - count + 0.5) / (count + 0.5)))
                reasons[sid] = f"matched namespace {namespace}"
        scores[sid] = score
    return scores, reasons, decision_eligible


def _propagated_hops(board, seeds, files):
    for row in board._conn.execute("""
        UNWIND $seeds AS seed MATCH (s:Symbol {id:seed})-[r:CALLS]-(n:Symbol)
        WHERE s <> n RETURN seed, n.id AS id, count(CASE WHEN startNode(r) = s THEN 1 END) AS outgoing
    """, {"seeds": list(seeds)}):
        seed = row["seed"]
        direction = "CALLS from" if row["outgoing"] else "CALLS to"
        yield row["id"], min(4, 0.25 * seeds[seed]), "call", f"{direction} {seed.split('::', 1)[1]}"

    for row in board._conn.execute("""
        UNWIND $files AS path MATCH (f:File {path:path})-[r:IMPORTS]-(g:File) WHERE f <> g
        WITH path, g, count(CASE WHEN startNode(r) = f THEN 1 END) AS outgoing
        MATCH (g)-[:DEFINES]->(s:Symbol) RETURN path, g.path AS target, outgoing, collect(s.id) AS ids
    """, {"files": list(files)}):
        path, target = Path(row["path"]).name, Path(row["target"]).name
        via = f"{path} IMPORTS {target}" if row["outgoing"] else f"{target} IMPORTS {path}"
        for sid in row["ids"]:
            yield sid, min(2, 0.1 * files[row["path"]]), "import", via


def documented_commits(board: Board, decision_ids: list[str]) -> dict[str, str]:
    """Look up the commit linked by log_decision's about_commit argument."""
    rows = board._conn.execute("""
        UNWIND $ids AS id MATCH (:Decision {id:id})-[:DOCUMENTS]->(c:Commit)
        RETURN id, c.sha AS sha
    """, {"ids": decision_ids})
    return {row["id"]: row["sha"] for row in rows}


def _decision_hops(board, repo_root, decisions, symbols, eligible):
    # A bare hunk header can name a method shared by several classes. Require
    # its current declaration line in that case so only the edited method wins.
    paths = {symbols[sid]["path"] for sid in eligible}
    declarations = defaultdict(lambda: defaultdict(list))
    for row in symbols.values():
        if row["path"] in paths:
            declarations[row["path"]][row["name"]].append(row)
    commits = documented_commits(board, [d["id"] for d in decisions])
    for rank, decision in enumerate(decisions, 1):
        decision_id = decision["id"]
        for path in paths.intersection(decision["about_paths"]):
            for anchor in decision_anchors(repo_root, commits.get(decision_id, decision_id), path):
                match = re.match(r"(?:async def|def|class)\s+(\w+)", anchor["symbol"])
                if not match:
                    continue
                candidates = declarations[path][match[1]]
                if "line" in anchor:
                    candidates = [row for row in candidates if row["line"] == anchor["line"]]
                if len(candidates) == 1 and candidates[0]["id"] in eligible:
                    sid = candidates[0]["id"]
                    symbol = sid[len(path) + 2:]
                    yield sid, 6 / rank, "decision", f"decision {decision_id[:7]} touched {symbol}"


def _also_check(board, paths):
    # A partner can appear once per hit file. Keep its strongest pairwise count.
    with board._tx(write=False):
        pairs = board._co_changes_in_tx(sorted(paths), limit=3 * len(paths), min_shared=2)
    shared = {}
    for pair in pairs:
        shared.setdefault(pair["partner"], pair["shared"])
    return [{"path": path, "shared": count} for path, count in list(shared.items())[:3]]


def locate(board: Board, repo_root: Path | None, task: str, k: int, use_anchors: bool) -> dict:
    terms = _words(task)
    empty = {"hits": [], "decisions": [], "also_check": []}
    if k <= 0 or not terms:
        return empty
    rows = board._conn.execute("""
        MATCH (s:Symbol) RETURN s.id AS id, s.path AS path, s.name AS name,
                                s.kind AS kind, s.line AS line ORDER BY line, id
    """).data()
    symbols = {row["id"]: row for row in rows}
    lexical, reasons, decision_eligible = _lexical_scores(rows, terms, task)
    if not lexical:
        return empty
    mentions_tests = bool(terms & {"test", "tests", "testing", "pytest", "unittest"})
    weights = {sid: 0.5 if not mentions_tests and {"docs", "tests"}.intersection(Path(symbols[sid]["path"]).parts)
               else 1 for sid in lexical}
    seeds = sorted(lexical, key=lambda sid: (-lexical[sid] * weights[sid], sid))[:15]
    seed_scores = {sid: lexical[sid] * weights[sid] for sid in seeds}
    file_scores = defaultdict(float)
    for sid, score in seed_scores.items():
        path = symbols[sid]["path"]
        file_scores[path] = max(file_scores[path], score)
    decisions = board.recall_decisions(task, k=5)["results"]
    evidence = defaultdict(dict)
    # Bound each kind of graph evidence so many incoming edges cannot drown
    # out a strong lexical match. Unmatched neighbors remain pointers only.
    hops_by_source = [_propagated_hops(board, seed_scores, file_scores)]
    if use_anchors and repo_root and decisions and decision_eligible:
        hops_by_source.append(_decision_hops(board, repo_root, decisions, symbols, decision_eligible))
    for hops in hops_by_source:
        for sid, weight, kind, via in hops:
            if sid in lexical:
                evidence[sid][kind] = max(evidence[sid].get(kind, (0, "")), (weight, via))
    scores = {sid: (score + sum(w for w, _ in evidence[sid].values())) * weights[sid]
              for sid, score in lexical.items()}
    winners = sorted(scores, key=lambda sid: (-scores[sid], sid))[:k]
    neighbors = defaultdict(set)
    for row in board._conn.execute("""
        UNWIND $ids AS id MATCH (s:Symbol {id:id})-[:CALLS]-(n:Symbol) WHERE s <> n
        RETURN id, n.id AS neighbor
    """, {"ids": winners}):
        neighbors[row["id"]].add(row["neighbor"].replace("::", ":", 1))

    files = {symbols[sid]["path"] for sid in winners}
    imports = defaultdict(set)
    for row in board._conn.execute("""
        UNWIND $files AS path MATCH (f:File {path:path})-[:IMPORTS]-(g:File) WHERE f <> g
        RETURN DISTINCT path, g.path AS neighbor
    """, {"files": sorted(files)}):
        imports[row["path"]].add(row["neighbor"])
    by_file = defaultdict(list)
    for row in rows:
        if row["path"] in files:
            by_file[row["path"]].append(row)
    ranges = {}
    for path, declarations in by_file.items():
        length = declarations[-1]["line"]
        if repo_root:
            try:
                length = len(_source_file(repo_root, path).read_bytes().splitlines())
            except (OSError, ValueError):
                pass  # The indexed declaration lines are still available.
        ranges.update(_symbol_ranges(declarations, length))
    hits = []
    for sid in winners:
        row = symbols[sid]
        symbol = sid[len(row["path"]) + 2:]
        chain = [reasons[sid]] if sid in reasons else []
        chain.extend(evidence[sid][kind][1] for kind in ("decision", "call", "import") if kind in evidence[sid])
        via = "; ".join(chain) or "matched " + ", ".join(sorted(terms & _words(f"{row['path']} {symbol}")))
        pointers = sorted(neighbors[sid]) + sorted(imports[row["path"]])
        hits.append({"path": row["path"], "symbol": symbol, "kind": row["kind"], "lines": ranges[sid],
                     "via": via[:140], "neighbors": pointers[:3]})
    overlapping = [{"id": d["id"], "summary": d["summary"][:120]}
                   for d in decisions if files.intersection(d["about_paths"])]
    return {"hits": hits, "decisions": overlapping[:2], "also_check": _also_check(board, files)}


@lru_cache(maxsize=256)
def _commit_diff(repo_root: Path, sha: str, path: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo_root), "--literal-pathspecs", "show", "--no-ext-diff", "--no-textconv",
         "--no-color", "-U0", "--format=", sha, "--", path],
        capture_output=True, encoding="utf-8", errors="replace", check=True, timeout=10,
    ).stdout


def decision_anchors(repo_root: Path | None, decision_id: str, path: str) -> list[dict[str, Any]]:
    """Where a decision's commit touched this file: enclosing symbol and its current line."""
    sha = decision_id.split("-", 1)[0]
    if repo_root is None or len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
        return []
    try:
        current = _source_file(repo_root, path).read_text(errors="replace").splitlines()
        diff = _commit_diff(repo_root, sha, path)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    out: list[dict[str, Any]] = []
    hunks: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        if line.startswith("@@"):
            parts = line.split("@@")
            hunks.append((parts[2].strip() if len(parts) > 2 else "", []))
        elif hunks and line.startswith("+") and not line.startswith("+++"):
            hunks[-1][1].append(line[1:])
    stripped = [t.strip() for t in current]
    seen = set()
    if len(hunks) == 1 and not hunks[0][0] and len(hunks[0][1]) >= len(current) - 2:
        for i, text in enumerate(current):
            m = re.match(r"(async def|def|class)\s+(\w+)", text)
            if m:
                out.append({"symbol": f"{m.group(1)} {m.group(2)}", "line": i + 1})
                if len(out) >= ANCHOR_LIMIT:
                    break
        hunks = []
    for ctx, added in hunks:
        if ctx.startswith(("from ", "import ")):
            ctx = ""
        at = None
        for text in added:
            probe = text.strip()
            if len(probe) > 8 and probe in stripped:
                at = stripped.index(probe) + 1
                break
        symbol, symbol_line = ctx, None
        if at:
            for i in range(at - 1, -1, -1):
                m = re.match(r"\s*(async def|def|class)\s+(\w+)", current[i])
                if m:
                    symbol, symbol_line = f"{m.group(1)} {m.group(2)}", i + 1
                    break
        if not symbol:
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        anchor: dict[str, Any] = {"symbol": symbol[:90]}
        if symbol_line:
            anchor["line"] = symbol_line
        elif at:
            anchor["line"] = at
        out.append(anchor)
        if len(out) >= ANCHOR_LIMIT:
            break
    return out
