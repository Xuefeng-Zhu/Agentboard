"""Regressions that would invalidate the historical backtest."""

from agentboard.eval.history import pair_evidence, prerequisites
from agentboard.eval.replay import new_board, schedule, score


def test_predecessors_use_strictly_past_cochanges_and_most_recent_writer():
    tasks = [{"files": files} for files in (["a"], ["a"], ["b"], ["c"])]
    past = [{"files": ["a", "b"]}, {"files": ["a", "b", "c"]}]
    assert prerequisites(past, tasks) == [[0, 1], [1, 2]]


def test_waits_use_live_graph_but_scoring_requires_independent_evidence():
    tasks = [dict(sha=p, files=[p]) for p in "abcd"]
    with new_board() as board:
        with board._tx():
            board._conn.execute("""
                CREATE (a:File {path:'a'}), (b:File {path:'b'}), (c:File {path:'c'}),
                       (a)-[:IMPORTS {confidence:'EXTRACTED'}]->(b),
                       (b)-[:IMPORTS {confidence:'RESOLVED'}]->(c),
                       (s:Symbol {path:'a',id:'a::s'})-[:CALLS {confidence:'INFERRED'}]->
                       (t:Symbol {path:'d',id:'d::t'})
            """)
        evidence = pair_evidence(board, tasks, [dict(sha="later", files=["a", "c", "d"])])
        assert [e["pair"] for e in evidence["indirect"]] == [[0, 1], [0, 3]]
        assert evidence["indirect"][1]["confirmation_sha"] == "later"
        deps = [[0, 2]]
        runs = {arm: schedule(board, arm, tasks, deps, [1, 2, 3, 0], [2] * 4, 4)
                for arm in ("full", "no_deps", "no_impact", "git", "locks")}
        result = {arm: score(trace, 4, deps, evidence) for arm, trace in runs.items()}
        assert result["full"]["indirect"] == result["full"]["violations"] == 0
        assert result["no_impact"]["warning_wait"] == 0 < result["full"]["warning_wait"]
        assert result["no_impact"]["indirect"] > 0
        assert result["no_deps"]["violations"] == 1
        assert result["git"] == result["locks"]


def test_collision_counts_pairs_once_and_excludes_touching_interval_boundaries():
    trace = [[0, 0, 0, 2], [1, 0, 0, 2], [0, 2, 2, 3]]
    evidence = {"direct": [{"pair": [0, 1]}, {"pair": [1, 2]}], "indirect": []}
    assert score(trace, 2, [[0, 1], [1, 2]], evidence) == dict(
        direct=1, indirect=0, violations=1, makespan=3, idle=1, overlapping_pairs=1, warning_wait=0, throughput=1.0)
