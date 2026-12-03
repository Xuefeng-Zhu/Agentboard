import subprocess

import pytest

from agentboard.eval import memory
from agentboard.eval.history import Change, relevant
from agentboard.eval.ranking import board_predictions


def test_walk_forward_hides_target_tree_and_decision(tmp_path, monkeypatch):
    repo = tmp_path / "fixture"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args]).decode().strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    chain = []
    for i, message in enumerate(["base", "change parser", "change parser again", "change parser with token"]):
        (repo / "parser.py").write_text(f"def parse():\n    return {i}\n")
        if i == 3:
            (repo / "brand_new").write_text("token\n")
        git("add", ".")
        git("-c", "core.hooksPath=/dev/null", "commit", "-qm", message)
        chain.append(git("rev-parse", "HEAD"))

    monkeypatch.setattr(memory, "prepare", lambda *_: chain)
    monkeypatch.setattr(memory, "BLOCK", 1)
    monkeypatch.setattr(memory, "PINS", {"fixture": chain[-1]})
    original = memory.predict

    def inspect(board, repo, query, history, candidates):
        assert query == "change parser with token"
        assert "brand_new" not in candidates
        rows = board.read_query("""
            MATCH (d:Decision)-[:DOCUMENTS]->(c:Commit), (d)-[:ABOUT]->(s:Symbol)
            RETURN d.id AS id, c.sha AS sha, s.id AS symbol ORDER BY sha
        """)["rows"]
        assert rows == [{"id": sha, "sha": sha, "symbol": "parser.py::parse"} for sha in sorted(chain[1:3])]
        return original(board, repo, query, history, candidates)

    monkeypatch.setattr(memory, "predict", inspect)
    case, = memory.replay(repo, "fixture", "newer", False)["cases"]
    assert case["parent"] == chain[-2]
    assert case["absent_in_parent"] == ["brand_new"]
    assert set(case["relevant"]) == set(chain[1:3])
    for arm in case["rankings"].values():
        assert "brand_new" not in arm["files"]
        assert set(arm["decisions"]) <= set(chain[1:3])
    assert memory.summarize([case])["files"]["full"]["recall5"] == 0.5


def test_labels_require_specific_evidence_and_report_empty_denominator():
    earlier = Change("0123456789", "first", ("app.py",), frozenset({"app.py::run"}))
    other = Change("0123456abc", "second", ("app.py",), frozenset({"app.py::walk"}))

    def labels(message, path="app.py"):
        return relevant(Change("later", message, (path,), frozenset()), [earlier, other])

    assert not labels("edit the same file")
    assert not labels("reverts 0123456")
    assert not labels("reverts 012345678", "unrelated.py")
    assert labels("reverts 012345678") == {earlier.sha: {"functions": [], "referenced": True}}
    ranks = {arm: {"files": [], "decisions": []} for arm in memory.ARMS}
    summary = memory.summarize([{"files": ["new"], "relevant": {}, "rankings": ranks}])
    assert summary["decisions"]["full"]["mrr"] is None
    assert summary["files"]["full"]["mrr"] == 0
    assert summary["files"]["full"]["inverse_mrr"] is None


def test_fallback_cannot_be_scored_as_native():
    class Fallback:
        def recall_decisions(self, query, k, *, ranker):
            return {"backend": "python_cosine"}

    with pytest.raises(RuntimeError, match="native"):
        board_predictions(Fallback(), "query", [], set())


def test_independent_repo_cannot_enter_development(tmp_path):
    with pytest.raises(ValueError, match="excluded"):
        memory.replay(tmp_path, "more-itertools", "older", False)


def test_paired_sign_test_counts_discordant_queries_only():
    def case(full, frequent, truth=("a",)):
        return {"relevant": truth, "rankings": {
            "full": {"decisions": full}, "frequent": {"decisions": frequent},
        }}
    cases = [case(["a"], [])] * 4 + [case(["a"], ["a"]), case([], []), case([], [], ())]
    assert memory.paired_hit5(cases, "decisions", "frequent") == {
        "wins": 4, "losses": 0, "both": 1, "neither": 1, "p_two_sided": 0.125,
    }
