"""Exercise code and live coordination together against a real Git index and Relate store."""

import json
import subprocess

import pytest

from agentboard import codegraph
from agentboard.cli import main
from agentboard.server import _compact_why
from agentboard.store import Board


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo).decode().strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    files = {
        ".gitignore": "*.ignored.py\n",
        "hidden.ignored.py": "def invisible(): pass",
        "pkg/__init__.py": "",
        "pkg/core.py": "class Engine:\n    def tick(self): pass\n",
        "pkg/use.py": "from .core import Engine\ndef run(): Engine().tick()\n",
        "app.py": "from pkg.use import run\ndef main(): run()\n",
        "test_app.py": "import app\ndef exercise(): app.main()\n",
        "four.py": "import test_app\ndef beyond(): test_app.exercise()\n",
        "ui/lib.js": "export function render() {}\n",
        "ui/app.js": 'import {render} from "./lib";\nexport const show = () => render();\n',
        "ui/view.ts": 'import "./app.js";\nclass View { open(): void { show(); } }\n',
    }
    for path, content in files.items():
        dest = tmp_path / path
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(content)
    git(tmp_path, "add", ".")
    return tmp_path


def edges(board, rel):
    key = "path" if rel == "IMPORTS" else "id"
    rows = board.read_query(f"MATCH (a)-[:{rel}]->(b) RETURN a.{key} AS src, b.{key} AS dst")["rows"]
    return {(r["src"], r["dst"]) for r in rows}


def test_index_blobs_symbols_and_edges(repo):
    (repo / "pkg/core.py").write_text("def unstaged(): pass\n")
    with Board.open(":memory:") as board:
        result = board.index_code(repo=repo)
        assert len(result["indexed"]) == 9 and not result["skipped"]
        assert ("pkg/use.py", "pkg/core.py") in edges(board, "IMPORTS")
        assert ("ui/app.js", "ui/lib.js") in edges(board, "IMPORTS")
        assert ("ui/view.ts", "ui/app.js") in edges(board, "IMPORTS")
        assert ("ui/app.js::show", "ui/lib.js::render") in edges(board, "CALLS")
        assert ("pkg/use.py::run", "pkg/core.py::Engine.tick") in edges(board, "CALLS")
        assert ("ui/view.ts::View.open", "ui/app.js::show") in edges(board, "CALLS")
        props = board.read_query("""
            MATCH (f:File)-[:DEFINES]->(s:Symbol {name:'tick'})
            RETURN f.sha AS sha, f.lang AS lang, s.kind AS kind, s.line AS line
        """)["rows"]
        assert props == [dict(sha=git(repo, "rev-parse", ":pkg/core.py"), lang="python", kind="method", line=2)]
        assert board.impact("unstaged")["status"] == "not_found"


def test_incremental_reresolves_unchanged_references_and_preserves_history(repo, monkeypatch):
    with Board.open(repo / "board") as board:
        board.index_code(repo=repo)
        board.log_decision("A", "Use Engine", "", about_paths=["pkg/core.py"])
        parsed = []
        parse = codegraph.parse

        def record(path, lang, blob):
            parsed.append(path)
            return parse(path, lang, blob)

        monkeypatch.setattr(codegraph, "parse", record)
        assert board.index_code(repo=repo) == {"indexed": [], "removed": [], "skipped": []}
        assert not parsed
        (repo / "duplicate.py").write_text("def run(): pass\n")
        git(repo, "add", "duplicate.py")
        board.index_code(["duplicate.py"], repo=repo)
        assert parsed == ["duplicate.py"]
        assert board.impact("run")["candidates"] == ["duplicate.py::run", "pkg/use.py::run"]
        assert ("app.py::main", "pkg/use.py::run") in edges(board, "CALLS")
        assert all(dst != "duplicate.py::run" for _, dst in edges(board, "CALLS"))

        git(repo, "rm", "--cached", "duplicate.py", "pkg/core.py")
        result = board.index_code(repo=repo)
        assert result["removed"] == ["duplicate.py", "pkg/core.py"]
        assert parsed == ["duplicate.py"]
        assert ("app.py::main", "pkg/use.py::run") in edges(board, "CALLS")
        assert ("pkg/use.py", "pkg/core.py") not in edges(board, "IMPORTS")
        assert board.impact("tick")["status"] == board.impact("pkg/core.py")["status"] == "not_found"
        assert board.why("pkg/core.py")["decisions"][0]["summary"] == "Use Engine"
        assert "duplicate.py" not in board.board_snapshot()["files"]


def test_impact_live_claims_tasks_decisions_and_depth(repo):
    with Board.open(":memory:") as board:
        board.plan_tasks([{"id": "UI", "title": "Use the engine", "touches": ["pkg/use.py"]}])
        board.take_task("bob", "UI")
        board.claim_files("bob", ["pkg/use.py"], "UI")
        board.claim_files("alice", ["app.py"])
        board.claim_files("old", ["test_app.py"], ttl_minutes=-1)
        board.log_decision("bob", "Use the existing engine", "", about_task="UI", decision_id="D1")
        board.index_code(repo=repo)
        board.log_decision("alice", "Keep the entry point", "", about_symbols=["main"], decision_id="D2")

        result = board.impact("pkg/core.py", agent="alice")
        hits = {(h["id"], h["depth"]) for h in result["dependents"]}
        assert hits == {("pkg/use.py::run", 1), ("pkg/use.py", 1), ("app.py::main", 2),
                        ("app.py", 2), ("test_app.py::exercise", 3), ("test_app.py", 3)}
        assert result["claims"] == result["tasks"] == [dict(path="pkg/use.py", agent="bob", task_id="UI")]
        assert {(d["id"], d["about"]) for d in result["decisions"]} == {("D1", "UI"), ("D2", "app.py::main")}
        result = board.impact("pkg/core.py::Engine.tick", agent="bob")
        assert ("pkg/use.py::run", 1) in {(h["id"], h["depth"]) for h in result["dependents"]}
        assert result["claims"] == [dict(path="app.py", agent="alice", task_id=None)]


def test_claim_warnings_and_claimed_dashboard_edges(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.plan_tasks([{"id": "JS", "title": "Render"}])
        assert not board.claim_files("bob", ["ui/app.js"], "JS")["warnings"]
        result = board.claim_files("alice", ["ui/lib.js"])
        assert result["granted"] and not result["conflict"]
        assert result["warnings"] == [dict(requested_path="ui/lib.js", direction="depended_on_by", depth=1,
                                           path="ui/app.js", agent="bob", task_id="JS")]
        result = board.claim_files("bob", ["ui/app.js"], "JS")
        assert result["warnings"][0]["direction"] == "depends_on"
        assert board.board_snapshot()["imports"] == [dict(source="ui/app.js", target="ui/lib.js")]
        assert board.claim_files("alice", ["ui/app.js"])["conflict"]
        board.release("alice", ["ui/lib.js"])
        assert not board.board_snapshot()["imports"]
        assert not board.claim_files("bob", ["ui/lib.js"])["warnings"]


def test_ast_fallback_and_missing_js_grammar(repo, monkeypatch):
    monkeypatch.setattr(codegraph, "_language", lambda lang: None)
    with Board.open(":memory:") as board:
        result = board.index_code(repo=repo)
        assert result["skipped"] == ["ui/app.js", "ui/lib.js", "ui/view.ts"]
        assert ("pkg/use.py", "pkg/core.py") in edges(board, "IMPORTS")
        assert ("pkg/use.py::run", "pkg/core.py::Engine.tick") in edges(board, "CALLS")


def test_cli_index_and_impact(repo, capsys):
    assert main(["index", "--repo", str(repo), "--json"]) == 0
    assert "ui/app.js" in json.loads(capsys.readouterr().out)["indexed"]
    args = ["impact", "render", "--db", str(repo / ".agentboard/board")]
    assert main(args + ["--json"]) == 0
    assert any(h["id"] == "ui/app.js::show" for h in json.loads(capsys.readouterr().out)["dependents"])
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "ui/app.js::show" in text and "[RESOLVED]" in text
    assert main(args + ["--min-confidence", "RESOLVED", "--json"]) == 0
    assert [h["id"] for h in json.loads(capsys.readouterr().out)["dependents"]] == ["ui/app.js::show"]
    route = ["path", "app.py", "run", "--db", str(repo / ".agentboard/board")]
    assert main(route) == 0
    assert "CALLS [RESOLVED · import-path]→ pkg/use.py::run" in capsys.readouterr().out
    assert main(route + ["--json", "--max-hops", "1"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "no_path"


def test_changed_definitions_keep_symbol_decisions_and_drop_stale_calls(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.log_decision("dev", "Stable entry point", "", about_symbols=["pkg/use.py::run"])
        (repo / "pkg/use.py").write_text("\n\ndef run(): pass\n")
        git(repo, "add", "pkg/use.py")
        board.index_code(["pkg/use.py"], repo=repo)
        assert ("pkg/use.py", "pkg/core.py") not in edges(board, "IMPORTS")
        assert ("pkg/use.py::run", "pkg/core.py::Engine.tick") not in edges(board, "CALLS")
        assert board.impact("run")["decisions"][0]["summary"] == "Stable entry point"
        assert board.read_query("MATCH (s:Symbol {name:'run'}) RETURN s.line AS line")["rows"] == [{"line": 3}]


def test_readme_impact_query_crosses_into_live_claims(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.claim_files("dev", ["app.py"])
        rows = board.read_query("""
            MATCH (:File {path: $path})<-[:IMPORTS*1..3]-(f:File)<-[c:CLAIMS]-(a:Agent)
            WHERE c.expires_at > $now
            RETURN DISTINCT f.path AS dependent, a.name AS agent, c.task_id AS task
        """, params={"path": "pkg/core.py", "now": "2000-01-01T00:00:00.000000Z"})["rows"]
        assert rows == [{"dependent": "app.py", "agent": "dev", "task": None}]


def test_server_indexes_empty_board_and_exposes_impact(repo):
    from starlette.testclient import TestClient
    from agentboard.server import create_server

    mcp, worker = create_server(repo / ".agentboard/board")
    with TestClient(mcp.streamable_http_app(streamable_http_path="/mcp")) as client:
        worker.call("claim_files", "alice", ["pkg/core.py", "app.py"])
        worker.call("claim_files", "bob", ["pkg/use.py"])
        res = client.get("/api/impact", params={"target": "pkg/core.py"})
        assert res.status_code == 200
        assert res.json()["excluded_agent"] == "alice"
        assert res.json()["claims"] == [dict(agent="bob", path="pkg/use.py", task_id=None)]
        assert client.get("/api/impact").status_code == 400
        assert client.get("/api/impact", params={"target": "run", "min_confidence": "bad"}).status_code == 400
        path = client.get("/api/path", params={"source": "main", "target": "Engine"}).json()
        assert path["paths"][0]["hops"][0]["via"] == "import-path"
        assert {c["agent"] for c in path["claims"]} == {"alice", "bob"}
        assert client.get("/api/path", params={"source": "main"}).status_code == 400
        assert client.get("/api/path", params={"source": "main", "target": "run", "max_hops": -1}).status_code == 400
        result = client.portal.call(mcp.call_tool, "code_path", {"source": "main", "target": "Engine"})
        assert result.structured_content == path
        result = client.portal.call(mcp.call_tool, "impact", {"path_or_symbol": "show", "min_confidence": "RESOLVED"})
        assert result.structured_content["dependents"] == []
        worker.call("log_decision", "alice", "Keep the engine API", "Used by the runner",
                    about_paths=["pkg/core.py"], decision_id="core")
        args = {"path": "pkg/use.py"}
        result = client.portal.call(mcp.call_tool, "why", args)
        assert result.structured_content is None
        block, = result.content
        direct = json.loads(block.text)
        assert "related_decisions" not in direct
        result = client.portal.call(mcp.call_tool, "why", {**args, "depth": 1})
        expanded = json.loads(result.content[0].text)
        decision, = expanded["related_decisions"]
        assert decision["id"] == "core" and decision["route"][0]["type"] == "IMPORTS"
        assert _compact_why(client.get("/api/why", params={**args, "depth": 1}).json()) == expanded
        # The same decision can be found by both recall and a code edge.
        assert expanded["related"][0]["id"] == decision["id"]
        assert expanded["related"][0]["summary"] == "Keep the engine API"
        assert "summary" not in decision and "rationale" not in decision

        for i in range(5):
            worker.call("log_decision", "alice", f"Engine rule {i}", "Used by the runner",
                        about_paths=["pkg/core.py"], decision_id=f"rule-{i}")
        result = client.portal.call(mcp.call_tool, "why", {**args, "depth": 1})
        expanded = json.loads(result.content[0].text)
        assert [row["id"] for row in expanded["related_decisions"]] == ["core", "rule-0", "rule-1", "rule-2", "rule-3"]
        assert expanded["related_decisions_total"] == 6
        assert client.get("/api/why", params={**args, "depth": 4}).status_code == 400


def test_partial_index_resolves_new_module_and_invalidates_ambiguous_import(repo):
    with Board.open(":memory:") as board:
        board.index_code(["ui/app.js"], repo=repo)
        assert not edges(board, "IMPORTS")
        board.index_code(["ui/lib.js"], repo=repo)
        assert edges(board, "IMPORTS") == {("ui/app.js", "ui/lib.js")}
        (repo / "ui/lib.ts").write_text("export function other() {}")
        git(repo, "add", "ui/lib.ts")
        board.index_code(["ui/lib.ts"], repo=repo)
        assert not edges(board, "IMPORTS")
        (repo / "ui/lib.js").write_text("export const value = 0;")
        git(repo, "add", "ui/lib.js")
        board.index_code(["ui/lib.js"], repo=repo)
        assert board.impact("render")["status"] == "not_found"
        assert not edges(board, "CALLS")


@pytest.mark.parametrize("parser", ["tree-sitter", "ast"])
def test_edge_evidence_and_confidence_filter(repo, monkeypatch, parser):
    if parser == "ast":
        monkeypatch.setattr(codegraph, "_language", lambda lang: None)
    (repo / "extra.py").write_text(
        "from pkg.use import run as entry\n"
        "def run(): pass\n"
        "def via_alias(): entry()\n"
        "def speculative(): exercise()\n"
        "def downstream(): speculative()\n"
    )
    (repo / "unknown.py").write_text("def unresolved(obj): obj.run()\n")
    git(repo, "add", "extra.py", "unknown.py")
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        rows = board.read_query("""
            MATCH (a)-[r:IMPORTS|DEFINES|CALLS]->(b)
            RETURN coalesce(a.id, a.path) AS src, coalesce(b.id, b.path) AS dst,
                   r.confidence AS confidence, r.via AS via
        """)["rows"]
        tags = {(r["src"], r["dst"]): (r["confidence"], r["via"]) for r in rows}
        assert all(c in codegraph.CONFIDENCE and v in (parser, "import-path", "unique-name")
                   for c, v in tags.values())
        assert tags["pkg/core.py", "pkg/core.py::Engine.tick"] == ("EXTRACTED", parser)
        assert tags["pkg/use.py", "pkg/core.py"] == ("EXTRACTED", parser)
        assert tags["app.py", "pkg/use.py"] == ("RESOLVED", "import-path")
        assert tags["extra.py::via_alias", "pkg/use.py::run"] == ("RESOLVED", "import-path")
        assert tags["pkg/use.py::run", "pkg/core.py::Engine.tick"] == ("RESOLVED", "import-path")
        assert tags["extra.py::speculative", "test_app.py::exercise"] == ("INFERRED", "unique-name")
        assert not any(src == "unknown.py::unresolved" for src, dst in tags)
        if parser == "tree-sitter":
            assert tags["ui/app.js::show", "ui/lib.js::render"] == ("RESOLVED", "import-path")
            assert tags["ui/view.ts::View.open", "ui/app.js::show"] == ("INFERRED", "unique-name")
        board.claim_files("dev", ["extra.py"])
        hits = {r["id"]: r["confidence"] for r in board.impact("exercise")["dependents"]}
        assert hits == {"extra.py::speculative": "INFERRED", "extra.py::downstream": "INFERRED",
                        "four.py::beyond": "RESOLVED"}
        board.log_decision("dev", "Keep speculative call", "", about_symbols=["speculative"], decision_id="hint")
        hint, = board.impact("exercise")["decisions_on_dependents"]
        assert hint["id"] == "hint" and hint["route"][0]["confidence"] == "INFERRED"
        filtered = board.impact("exercise", min_confidence="RESOLVED")
        assert filtered["decisions_on_dependents"] == []
        assert [r["id"] for r in filtered["dependents"]] == ["four.py::beyond"]
        assert not filtered["claims"]
        assert not board.impact("exercise", min_confidence="EXTRACTED")["dependents"]
        with pytest.raises(ValueError, match="min_confidence"):
            board.impact("exercise", min_confidence="unknown")


def test_edge_retag_and_remove_on_partial_index(repo):
    (repo / "consumer.py").write_text("def consume(): run()\n")
    git(repo, "add", "consumer.py")
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)

        def confidence():
            route, = board.code_path("consume", "pkg/use.py::run")["paths"]
            return route["hops"][0]["confidence"]

        assert confidence() == "INFERRED"
        (repo / "consumer.py").write_text("from pkg.use import run\ndef consume(): run()\n")
        git(repo, "add", "consumer.py")
        board.index_code(["consumer.py"], repo=repo)
        assert confidence() == "RESOLVED"
        (repo / "consumer.py").write_text("def consume(): run()\n")
        (repo / "another.py").write_text("def run(): pass\n")
        git(repo, "add", "consumer.py", "another.py")
        board.index_code(["consumer.py", "another.py"], repo=repo)
        assert board.code_path("consume", "pkg/use.py::run")["status"] == "no_path"
        ambiguous = board.code_path("consume", "run")
        assert ambiguous["status"] == "ambiguous" and ambiguous["endpoint"] == "target"
        git(repo, "rm", "--cached", "another.py")
        board.index_code(["another.py"], repo=repo)
        assert confidence() == "INFERRED"


def test_code_paths_ties_bound_and_active_claims(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.plan_tasks([{"id": "build", "title": "Update the engine"}])
        board.claim_files("builder", ["pkg/use.py"], "build")
        board.claim_files("expired", ["pkg/core.py"], ttl_minutes=-1)
        board.claim_files("unrelated", ["ui/app.js"])
        result = board.code_path("app.py", "Engine", max_hops=3)
        assert result["status"] == "ok"
        assert {tuple(h["type"] for h in p["hops"]) for p in result["paths"]} == {
            ("IMPORTS", "IMPORTS", "DEFINES"), ("IMPORTS", "DEFINES", "CALLS"),
            ("DEFINES", "CALLS", "CALLS"),
        }
        assert result["claims"] == [dict(agent="builder", path="pkg/use.py", task_id="build")]
        symbols = board.code_path("main", "Engine")
        assert symbols["claims"] == result["claims"]  # The claimed file occurs only as a symbol owner.
        route, = symbols["paths"]
        assert [n["id"] for n in route["nodes"]] == ["app.py::main", "pkg/use.py::run", "pkg/core.py::Engine"]
        for hop, src, dst in zip(route["hops"], route["nodes"], route["nodes"][1:]):
            assert hop == dict(source=src["id"], target=dst["id"], type="CALLS",
                               confidence="RESOLVED", via="import-path")
        for a, b, bound in [("Engine", "app.py", 6), ("main", "render", 6), ("app.py", "Engine", 2),
                            ("app.py", "main", 0)]:
            result = board.code_path(a, b, bound)
            assert result["status"] == "no_path" and result["paths"] == result["claims"] == []
        same = board.code_path("run", "pkg/use.py::run", 0)
        assert same["paths"] == [dict(nodes=[dict(id="pkg/use.py::run", path="pkg/use.py", kind="symbol")], hops=[])]
        assert same["claims"] == symbols["claims"]
        missing = board.code_path("absent", "main")
        assert missing["status"] == "not_found" and missing["endpoint"] == "source"
        with pytest.raises(ValueError, match="max_hops"):
            board.code_path("main", "run", -1)


def test_refresh_legacy_code_index_without_blob_changes(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.log_decision("agent", "Preserve entry point", "", about_symbols=["main"])
        with board._tx():
            board._conn.execute("MATCH (f:File) REMOVE f.parser, f.bindings")
            board._conn.execute("MATCH ()-[r:IMPORTS|DEFINES|CALLS]->() REMOVE r.confidence, r.via")
        assert board.code_index_needs_refresh()
        with pytest.raises(ValueError, match="agentboard index"):
            board.impact("main")
        assert len(board.index_code(["app.py"], repo=repo)["indexed"]) == 9
        assert not board.code_index_needs_refresh()
        assert board.impact("main")["decisions"][0]["summary"] == "Preserve entry point"
        assert board.code_path("main", "run")["paths"][0]["hops"][0]["confidence"] == "RESOLVED"


def test_filtered_impact_takes_longer_supported_route(repo):
    (repo / "routes.py").write_text(
        "from pkg.use import run as entry\n"
        "def bridge(): entry()\n"
        "def both(obj): obj.run(); bridge()\n"
    )
    git(repo, "add", "routes.py")
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        for minimum, depth in (("INFERRED", 1), ("RESOLVED", 2)):
            hits = board.impact("run", min_confidence=minimum)["dependents"]
            hit, = [h for h in hits if h["id"] == "routes.py::both"]
            assert (hit["depth"], hit["confidence"]) == (depth, minimum)


def test_binary_source_blobs_cannot_create_or_keep_symbols(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.claim_files("owner", ["pkg/core.py"])
        (repo / "pkg/core.py").write_bytes(b"\x00\x01\ndef phantom(): pass\n")
        git(repo, "add", "pkg/core.py")
        # Simulate the previous parser having cached this exact binary blob.
        with board._tx():
            board._conn.execute("MATCH (f:File {path:'pkg/core.py'}) SET f.sha=$sha REMOVE f.index_version",
                                {"sha": git(repo, "rev-parse", ":pkg/core.py")})
        assert board.code_index_needs_refresh()
        assert board.index_code(repo=repo)["skipped"] == ["pkg/core.py"]
        for name in ("Engine", "phantom", "pkg/core.py"):
            assert board.impact(name)["status"] == "not_found"
        assert board.why("pkg/core.py")["current_claim"]["holder"] == "owner"
        assert not board.code_index_needs_refresh()


def test_log_decision_keeps_unindexed_symbol(tmp_path):
    from agentboard.store import Board
    board = Board.open(str(tmp_path / "board"))
    board.register_agent("a")
    out = board.log_decision("a", "Store API", "why", about_paths=["pkg/store.py"], about_symbols=["BookmarkStore"])
    assert out["about_symbols"] == []
    assert out["unresolved_symbols"] == [{"symbol": "BookmarkStore", "matches": 0}]
    board.close()


def test_record_commit_merges_abbreviated_sha(tmp_path):
    from agentboard.store import Board
    board = Board.open(str(tmp_path / "board"))
    full = "d4a5078bc1427691a8ffd9dd23fb944e6380205e"
    board.record_commit("d4a5078", "[T-1] store", ["a.py"])
    board.record_commit(full, "[T-1] store", ["a.py"], source="hook")
    board.record_commit("d4a5078b", "[T-1] store", ["a.py"])
    shas = [r["sha"] for r in board._conn.execute("MATCH (c:Commit) RETURN c.sha AS sha").fetchall()]
    assert shas == [full]
    board.close()


def test_decision_recall_follows_code_commit_and_import_edges(repo):
    from agentboard.decision_recall import graph_votes

    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.record_commit("abcde01", "Initial implementation", ["pkg/core.py"])
        board.log_decision("a", "Document the constraint", "", decision_id="commit",
                           about_commit="abcde01")
        board.log_decision("a", "Record the convention", "", decision_id="symbol", about_symbols=["tick"])
        board.log_decision("a", "Keep caller behavior", "", decision_id="caller", about_symbols=["run"])
        board.log_decision("a", "Unrelated text", "", decision_id="other", about_paths=["four.py"])

        def votes(impact):
            return {r["id"]: r["vote"] for r in graph_votes(board._conn, "tick", [], impact)}

        direct = votes(False)
        assert direct["symbol"] > direct["commit"] > 0
        assert "caller" not in direct
        expanded = votes(True)
        assert expanded["symbol"] > expanded["caller"] > 0
        assert "other" not in expanded
        assert board.recall_decisions("tick", k=1)["results"][0]["id"] == "symbol"
        why = board.why("pkg/core.py")
        assert {"symbol", "commit"} == {d["id"] for d in why["decisions"]}
        assert "caller" in {d["id"] for d in why["related"]}


def test_exact_recall_candidates_from_text_paths_and_symbols(repo):
    from agentboard.decision_recall import _exact_decisions

    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.log_decision("a", "Keep LEGACYREADER compatible", "Use render for display",
                           decision_id="text")
        board.log_decision("a", "Keep the layout", "", about_paths=["docs/schema.v2", "docs/LICENSE"],
                           about_symbols=["tick"], decision_id="links")
        for term, expected in [
            ("LegacyReader", ["text"]), ("render", ["text"]), ("schema.V2", ["links"]),
            ("Engine.tick", ["links"]), ("license", ["links"]), ("keep", []), ("v2", []),
        ]:
            assert _exact_decisions(board._conn, term) == expected


def test_why_includes_active_neighbor_decisions_with_shortest_receipts(repo):
    with Board.open(":memory:") as board:
        board.index_code(repo=repo)
        board.log_decision("a", "Old API", "", about_paths=["pkg/use.py"], decision_id="old")
        board.log_decision("a", "Keep the API", "Clients rely on it", about_paths=["pkg/use.py"],
                           decision_id="api", supersedes="old")
        board.log_decision("a", "Keep tick", "", about_symbols=["tick"], decision_id="symbol")
        board.log_decision("a", "Entry point", "", about_paths=["app.py"], decision_id="entry")

        direct = board.why("app.py")
        assert direct == board.why("app.py", depth=0)
        assert set(direct) == {"path", "decisions", "related", "commits", "current_claim",
                               "co_changes", "tasks", "contract_conflicts"}
        one = board.why("app.py", depth=1)
        assert {key: one[key] for key in direct} == direct
        api, = one["related_decisions"]
        assert api == dict(id="api", summary="Keep the API", rationale="Clients rely on it",
                           file="pkg/use.py", about="pkg/use.py", hops=1, direction="dependency",
                           route=[dict(source="app.py", target="pkg/use.py", type="IMPORTS",
                                       confidence="RESOLVED", via="import-path")],
                           active=True, supersedes=["old"], superseded_by=[])
        old, = one["superseded_related_decisions"]
        assert (old["id"], old["active"], old["superseded_by"]) == ("old", False, ["api"])

        two = board.why("app.py", 2)["related_decisions"]
        assert [d["id"] for d in two] == ["api", "symbol"]
        assert two[1]["hops"] == 2 and two[1]["file"] == "pkg/core.py"
        assert two[1]["route"] == [
            dict(source="app.py::main", target="pkg/use.py::run", type="CALLS",
                 confidence="RESOLVED", via="import-path"),
            dict(source="pkg/use.py::run", target="pkg/core.py::Engine.tick", type="CALLS",
                 confidence="RESOLVED", via="import-path"),
        ]
        dependents = board.impact("pkg/core.py")["decisions_on_dependents"]
        assert dependents == board.why("pkg/core.py", 3)["related_decisions"]
        assert [d["id"] for d in dependents] == ["api", "entry"]
        assert all(d["direction"] == "dependent" for d in dependents)
        assert [e["source"] for e in dependents[1]["route"]] == ["pkg/use.py", "app.py"]
        assert board.why("four.py", 2)["related_decisions"][0]["id"] == "entry"
        assert [d["id"] for d in board.why("four.py", 3)["related_decisions"]] == ["entry", "api"]
        for invalid in (-1, 4, 1.5):
            with pytest.raises(ValueError, match="depth"):
                board.why("app.py", invalid)


def test_why_cli_depth(repo, capsys):
    db = repo / "board"
    with Board.open(db) as board:
        board.index_code(repo=repo)
        board.log_decision("a", "Use the shared API", "Keep callers compatible", about_paths=["pkg/use.py"],
                           decision_id="D-api")
    args = ["why", "app.py", "--db", str(db)]
    assert main(args) == 0
    assert capsys.readouterr().out == "No decisions recorded about app.py.\n"
    assert main(args + ["--depth", "1"]) == 0
    output = capsys.readouterr().out
    assert "D-api" in output and "Keep callers compatible" in output
    assert "app.py —IMPORTS [RESOLVED · import-path]→ pkg/use.py" in output
    assert main(args + ["--depth", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["related_decisions"][0]["id"] == "D-api"


def test_why_follows_legacy_import_to_aliased_file_history(tmp_path):
    db = tmp_path / "board"
    with Board.open(db) as board:
        board.log_decision("a", "Legacy policy", "", about_paths=["b.py"], decision_id="old")
        board.log_decision("a", "Current policy", "", about_paths=["other.py"], supersedes="old",
                           decision_id="current")
        with board._tx():
            board._conn.execute("MATCH (f:File {path:'b.py'}) SET f.path = './b.py'")
            board._conn.execute("CREATE (:File {path:'a.py'})-[:IMPORTS]->(:File {path:'b.py'})")
    with Board.open(db, read_only=True) as board:
        result = board.why("a.py", 1)
        assert result["related_decisions"] == []
        old, = result["superseded_related_decisions"]
        assert old["file"] == "b.py" and old["superseded_by"] == ["current"]
        assert old["route"] == [dict(source="a.py", target="b.py", type="IMPORTS", confidence=None, via=None)]
