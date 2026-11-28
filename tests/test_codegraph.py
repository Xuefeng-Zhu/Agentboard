"""Exercise code and live coordination together against a real Git index and Relate store."""

import json
import subprocess

import pytest

from agentboard import codegraph
from agentboard.cli import main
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
        assert all(dst != "pkg/use.py::run" for _, dst in edges(board, "CALLS"))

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
    assert "ui/app.js::show" in capsys.readouterr().out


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
