"""Rank prior decisions by following code evidence in the current Relate graph."""

import re

GRAPH_WEIGHT = 2.0


# A similar decision supplies starting code nodes even when the query does not
# spell an identifier. Also recognize explicit file stems and function names.
CODE_SEEDS = """
CALL {
    UNWIND $semantic AS seed
    MATCH (:Decision {id:seed.id})-[:ABOUT]->(n)
    WHERE n:File OR n:Symbol
    WITH seed, collect(DISTINCT n) AS nodes
    UNWIND nodes AS n
    RETURN n, sum(seed.weight / size(nodes)) AS evidence
    UNION ALL
    MATCH (n:File)
    WITH n, toLower(last(split(n.path, '/'))) AS basename
    WHERE toLower(n.path) IN $identifiers OR basename IN $identifiers
          OR head(split(basename, '.')) IN $terms
    RETURN n, 3.0 AS evidence
    UNION ALL
    MATCH (n:Symbol)
    WHERE toLower(n.name) IN $terms OR toLower(n.id) IN $identifiers
    RETURN n, 3.0 AS evidence
    UNION ALL
    MATCH (n:Symbol)
    UNWIND split(toLower(n.name), '_') AS part
    WITH n, part WHERE size(part) >= 4 AND part IN $terms
    WITH part, collect(DISTINCT n) AS matches
    UNWIND matches AS n
    RETURN n, sum(1.0 / size(matches)) AS evidence
}
WITH n, sum(evidence) AS weight
RETURN n.path AS path, n.id AS symbol, weight
ORDER BY weight DESC, path, symbol LIMIT 20
"""

# Each path of evidence votes at most once per seed and decision. In
# particular, documenting a commit and naming its file is one file vote.
NEIGHBOURHOOD = """
    UNWIND $seeds AS origin
    MATCH (:File {path:origin.path})<-[:IMPORTS]-(g:File)
    WITH origin, collect(DISTINCT g.path) AS importers
    UNWIND importers AS path
    RETURN origin.path AS source, origin.symbol AS symbol, path,
           origin.weight AS weight, 0.5 / size(importers) AS attenuation
"""

VOTES = """
CALL {
    UNWIND $frontier AS seed
    MATCH (:File {path:seed.path})<-[:ABOUT]-(d:Decision)
    RETURN seed, d, 1.0 AS strength
    UNION ALL
    UNWIND $frontier AS seed
    MATCH (:File {path:seed.path})<-[:TOUCHES]-(:Commit)<-[:DOCUMENTS]-(d:Decision)
    RETURN seed, d, 1.0 AS strength
    UNION ALL
    UNWIND $frontier AS seed
    MATCH (:File {path:seed.path})<-[:TOUCHES]-(:Commit)<-[:PRODUCED]-(:Task)<-[:ABOUT]-(d:Decision)
    RETURN seed, d, 1.0 AS strength
    UNION ALL
    UNWIND $frontier AS seed
    MATCH (:File {path:seed.path})-[:DEFINES]->(s:Symbol)<-[:ABOUT]-(d:Decision)
    WHERE s.kind IN ['method','function']
    RETURN seed, d, CASE WHEN s.id = seed.symbol THEN 6.0 ELSE 2.0 END AS strength
}
WITH seed.source AS source, seed.symbol AS symbol, d,
     max(seed.weight * seed.attenuation * strength) AS evidence
RETURN d.id AS id, sum(evidence) AS vote ORDER BY vote DESC, id
"""


def graph_votes(conn, query, semantic, impact):
    identifiers = sorted(set(re.findall(r"[\w./:-]+", query.lower())))
    terms = sorted({t for t in re.findall(r"\w+", query.lower()) if len(t) > 1})
    seeds = conn.execute(CODE_SEEDS, {
        "terms": terms, "identifiers": identifiers, "semantic": semantic,
    }).fetchall()
    if not seeds:
        return []
    frontier = [dict(row, source=row["path"], attenuation=1.0) for row in seeds]
    if impact:
        neighbours = conn.execute(NEIGHBOURHOOD, {"seeds": frontier}).fetchall()
        frontier.extend(dict(row) for row in neighbours)
    return conn.execute(VOTES, {"frontier": frontier}).fetchall()


def rank(conn, query, vectors, impact):
    semantic = [{"id": row["id"], "weight": (2 * row["score"] - 1) / rank}
                for rank, row in enumerate(vectors[:10], 1) if row["score"] > 0.5]
    votes = graph_votes(conn, query, semantic, impact)
    # Fusion happens after aggregating paths, so a decision outside the
    # semantic shortlist can still enter through its code links.
    return conn.execute("""
        CALL {
            UNWIND $vectors AS v RETURN v.id AS id, v.weight AS similarity, 0.0 AS graph
            UNION ALL
            UNWIND $votes AS v RETURN v.id AS id, 0.0 AS similarity, v.vote / $peak AS graph
        }
        WITH id, sum(similarity) AS vector_rank_score, sum(graph) AS graph_score
        RETURN id, vector_rank_score, graph_score,
               (vector_rank_score + $weight * graph_score) / (1.0 + $weight) AS score
        ORDER BY score DESC, id
    """, {"vectors": [{"id": row["id"], "weight": 2 / (1 + rank)}
                      for rank, row in enumerate(vectors, 1)],
          "votes": [dict(row) for row in votes], "peak": votes[0]["vote"] if votes else 1.0,
          "weight": GRAPH_WEIGHT}).fetchall()
