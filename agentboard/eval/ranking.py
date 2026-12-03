"""Message-to-file and message-to-decision rankers. Inputs stop at the parent."""

from __future__ import annotations

import math
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from agentboard.eval.history import Change
from agentboard.store import Board

SEEDS = 10
FRONTIER = 5
STOP = set("a an and are as at be by for from in into is it of on or that the this to with".split())


def tokens(message):
    return [word for word in re.findall(r"[a-z0-9_]+", message.lower())
            if len(word) > 1 and word not in STOP]


def ranked(scores):
    return sorted(scores, key=lambda key: (-scores[key], key))


def bm25(history, terms):
    docs = [Counter(tokens(c.message)) for c in history]
    lengths = [d.total() for d in docs]
    avg = sum(lengths) / len(docs) or 1
    scores = Counter()
    for term in terms:
        df = sum(term in doc for doc in docs)
        idf = math.log1p((len(docs) - df + 0.5) / (df + 0.5))
        for change, doc, length in zip(history, docs, lengths):
            tf = doc[term]
            if tf:
                scores[change.sha] += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / avg))
    return ranked(scores)[:SEEDS]


def grep(repo, terms, file_count):
    if not terms:
        return []
    cmd = ["git", "-C", repo, "grep", "--threads=1", "--cached", "--no-color",
           "-I", "-i", "-w", "-F", "-o", "-z"]
    for term in terms:
        cmd.extend(["-e", term])
    result = subprocess.run(cmd + ["--"], capture_output=True)
    if result.returncode == 1:
        return []
    result.check_returncode()
    counts = defaultdict(Counter)
    for line in result.stdout.split(b"\n"):
        if line:
            path, term = line.split(b"\0", 1)
            counts[term.lower()][path.decode()] += 1
    scores = Counter()
    for matches in counts.values():
        idf = math.log1p(file_count / len(matches))
        for path, hits in matches.items():
            scores[path] += idf * (1 + math.log(hits))
    return ranked(scores)


def seed_files(seeds, paths_by_id, candidates):
    scores = Counter()
    for rank, sha in enumerate(seeds, 1):
        paths = paths_by_id[sha]
        for path in paths:
            if path in candidates:
                scores[path] += 1 / (rank * math.sqrt(len(paths)))
    return scores


def decision_votes(files, about):
    """Share each file's reciprocal-rank vote among its earlier decisions."""
    votes = Counter()
    for rank, path in enumerate(files[:SEEDS], 1):
        owners = about.get(path, ())
        for sha in owners:
            votes[sha] += 1 / (rank * len(owners))
    return votes


def board_predictions(board, query, terms, candidates):
    recall = board.recall_decisions(query, k=SEEDS, ranker="vector")
    if recall["backend"] != "relate_vector_index":
        raise RuntimeError("Evaluation requires Relate native vector SEARCH")
    vector = [r["id"] for r in recall["results"]]
    paths = {r["id"]: r["about_paths"] for r in recall["results"]}
    keyword_rows = board.read_query("""
        MATCH (d:Decision)
        UNWIND $terms AS term WITH d, term WHERE term IN d.terms
        WITH d, count(*) AS hits ORDER BY hits DESC, d.id LIMIT $k
        OPTIONAL MATCH (d)-[:ABOUT]->(f:File)
        RETURN d.id AS id, hits, collect(DISTINCT f.path) AS paths
        ORDER BY hits DESC, id
    """, {"terms": terms, "k": SEEDS})["rows"]
    keyword = [r["id"] for r in keyword_rows]
    paths.update({r["id"]: sorted(filter(None, r["paths"])) for r in keyword_rows})
    vectors = seed_files(vector, paths, candidates)
    keywords = seed_files(keyword, paths, candidates)
    frontiers = sorted(set(ranked(vectors)[:FRONTIER] + ranked(keywords)[:FRONTIER]))
    # The file-level, one-hop impact frontier of the indexed parent.
    imports = board.read_query("""
        MATCH (f:File)<-[:IMPORTS]-(g:File) WHERE f.path IN $seeds
        RETURN f.path AS path, collect(DISTINCT g.path) AS partners
    """, {"seeds": frontiers})["rows"]
    impact = {r["path"]: sorted(r["partners"]) for r in imports}
    cochange = {path: board.co_changes(path, limit=FRONTIER, min_shared=2) for path in frontiers}

    def expand(scores, use_impact):
        result = scores.copy()
        for path in ranked(scores)[:FRONTIER]:
            for row in cochange[path]:
                if row["partner"] in candidates:
                    result[row["partner"]] += 0.5 * scores[path] * row["ratio"]
            partners = impact.get(path, ())
            if use_impact:
                for partner in partners:
                    result[partner] += 0.5 * scores[path] / len(partners)
        return ranked(result)

    file_lists = {
        "previous_full": expand(vectors, True),
        "vector_only": ranked(vectors),
        "previous_no_impact": expand(vectors, False),
        "no_vector": expand(keywords, True),
    }
    lookup = sorted({p for files in file_lists.values() for p in files[:SEEDS]})
    rows = board.read_query("""
        MATCH (f:File)<-[:ABOUT]-(d:Decision) WHERE f.path IN $paths
        RETURN f.path AS path, collect(DISTINCT d.id) AS decisions
    """, {"paths": lookup})["rows"]
    about = {r["path"]: r["decisions"] for r in rows}
    arms = {}
    for arm, files in file_lists.items():
        seeds = keyword if arm == "no_vector" else vector
        decisions = seeds
        if arm != "vector_only":
            scores = decision_votes(files, about)
            for rank, sha in enumerate(seeds, 1):
                scores[sha] += 1 / rank
            decisions = ranked(scores)
        arms[arm] = {"files": files, "decisions": decisions}
    # E2b changes decision recall. Both new arms use the original full file list.
    for arm, ranker in [("full", "graph"), ("no_impact", "no_impact")]:
        result = board.recall_decisions(query, k=200, ranker=ranker)
        if result["backend"] != "relate_vector_index":
            raise RuntimeError("Evaluation requires Relate native vector SEARCH")
        arms[arm] = {"files": arms["previous_full"]["files"],
                     "decisions": [row["id"] for row in result["results"]]}
    return arms


def predict(board: Board, repo: Path, query: str, history: list[Change], candidates: set[str]):
    terms = sorted(set(tokens(query)))
    arms = board_predictions(board, query, terms, candidates)
    paths = {c.sha: c.paths for c in history}
    lex = bm25(history, terms)
    arms["bm25"] = {"files": ranked(seed_files(lex, paths, candidates)), "decisions": lex}
    frequency, last, about = Counter(), {}, defaultdict(list)
    for i, change in enumerate(history):
        for path in change.paths:
            if path in candidates:
                frequency[path] += 1
                last[path] = i
                about[path].append(change.sha)
    for arm, files in [("grep", grep(repo, terms, len(candidates))),
                       ("recent", ranked(last)), ("frequent", ranked(frequency))]:
        arms[arm] = {"files": files, "decisions": ranked(decision_votes(files, about))}
    return arms
