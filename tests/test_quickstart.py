"""Exercise repository onboarding with real Git histories and Relate stores."""

import asyncio
import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from agentboard import cli
from agentboard.hooks import write_server_info
from agentboard.server import create_server
from agentboard.store import Board, DEFAULT_STORE_PATH


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def init_repo(repo: Path) -> None:
    repo.mkdir(exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Quickstart Test")
    git(repo, "config", "user.email", "quickstart@example.org")


def commit(repo: Path, message: str, *paths: str) -> str:
    for path in paths:
        (repo / path).write_text(message, encoding="utf-8")
    git(repo, "add", "--", *paths)
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "project"
    init_repo(repo)
    for i in range(3):
        commit(repo, f"pair {i}", "a.py", "b.py")
    git(repo, "switch", "-qc", "side")
    commit(repo, "c alone", "c.py")
    git(repo, "switch", "-q", "main")
    commit(repo, "a alone", "a.py")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    commit(repo, "bulk", "one", "two", "three")
    return repo


def test_quickstart_report_and_rerun(repo, capsys):
    args = ["quickstart", str(repo), "--max-files", "2"]
    assert cli.main(args) == 0
    report = capsys.readouterr().out
    assert "Imported 5 commits, 3 files (1 skipped as bulk)." in report
    assert "Files that change together" in report
    assert "3/4 (75%)" in report
    url = "http://127.0.0.1:8765/mcp"
    configs = [json.loads(line) for line in report.splitlines() if line.startswith("{")]
    assert configs == [
        {"mcpServers": {"agentboard": {"type": "http", "url": url}}},
        {"mcpServers": {"agentboard": {"url": url}}},
    ]
    toml = report.split("Codex (~/.codex/config.toml)\n")[1].split("\n\n")[0]
    assert tomllib.loads(toml)["mcp_servers"]["agentboard"]["url"] == url

    store = repo / DEFAULT_STORE_PATH
    assert f"agentboard serve --db {store}" in report
    hook = repo / ".git/hooks/post-commit"
    before = hook.stat().st_mtime_ns
    assert cli.main([*args, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["imported"], data["files"], data["skipped_bulk"]) == (0, 0, 1)
    assert data["hook"]["already_installed"] and hook.stat().st_mtime_ns == before

    with Board.open(store) as board:
        snap = board.board_snapshot()
        commits = snap["commits"]
        assert len(commits) == 5 and snap["files"] == ["a.py", "b.py", "c.py"]
        assert {c["message"] for c in commits} == {"pair 0", "pair 1", "pair 2", "a alone", "c alone"}
        assert {c["source"] for c in commits} == {"history"}
        assert snap["event_count"] == 0
        pair, = board.co_changes("./a.py")
        assert pair == data["co_changes"][0] and len(data["co_changes"]) == 1
        assert (pair["partner"], pair["shared"], pair["total"], pair["ratio"]) == ("b.py", 3, 4, 0.75)
        shas = {c["sha"][:7] for c in commits if c["message"].startswith("pair")}
        assert len(set(pair["examples"])) == 2 and set(pair["examples"]) <= shas
        assert board.co_changes("b.py")[0]["ratio"] == 1
        assert board.co_changes("c.py") == board.co_changes("b.py", min_shared=4) == []
        assert board.co_changes(limit=0) == []
        assert board.why("a.py")["co_changes"] == [pair]
        hint = "a.py often changes with: b.py (3/4 commits)"
        assert hint in board.claim_files("codex", ["a.py"])["hints"]
        board.plan_tasks([{"id": "T-1", "title": "Edit A", "touches": ["a.py"]}])
        taken = board.take_next("codex")
        assert hint in taken["hints"] and taken["claimed_files"] == ["a.py"]


def test_limit_and_existing_agent_commit(repo, tmp_path, capsys):
    store = tmp_path / "my board"
    args = ["quickstart", str(repo), "--db", str(store), "--max-files", "2", "--json"]
    with Board.open(store) as board:
        sha = git(repo, "rev-parse", "side")
        board.plan_tasks([{"id": "T", "title": "Work on C"}])
        board.record_commit(sha, "already recorded", ["c.py"], "T")
    assert cli.main([*args, "--limit", "1"]) == 0
    limited = json.loads(capsys.readouterr().out)
    assert (limited["imported"], limited["skipped_bulk"]) == (0, 1)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["imported"] == 4
    assert not (repo / DEFAULT_STORE_PATH).exists()
    with Board.open(store, read_only=True) as board:
        c, = board.why("c.py")["commits"]
        assert (c["sha"], c["message"], c["task_id"], c["source"]) == (sha, "already recorded", "T", "agent")


def test_empty_history_and_unusual_git_names(tmp_path, capsys):
    repo = tmp_path / "repo"
    init_repo(repo)
    store = tmp_path / "store"
    args = ["quickstart", str(repo), "--db", str(store), "--json"]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["imported"] == 0
    # Keep these commits historical even though onboarding installed the hook.
    git(repo, "config", "core.hooksPath", str(tmp_path / "other-hooks"))
    path = "\nfile\t雪\r\n"
    commit(repo, "subject\n\nbody", path)
    git(repo, "commit", "--allow-empty", "-qm", "empty commit")
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["imported"] == 2
    with Board.open(store, read_only=True) as board:
        assert board.board_snapshot()["files"] == [path]
        assert board.why(path)["commits"][0]["message"] == "subject\n\nbody"


def test_quickstart_handles_writer_and_discovery(repo, capsys, monkeypatch):
    store = repo / DEFAULT_STORE_PATH
    args = ["quickstart", str(repo), "--json"]
    with Board.open(store):
        assert cli.main(args) == 1
        assert "Stop" in json.loads(capsys.readouterr().out)["error"]
    url = "http://127.0.0.1:12345/mcp"
    write_server_info(store, url)
    monkeypatch.setattr(cli, "_server_owns_store", lambda found, path: found == url and path == store)
    assert cli.main(args) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert url in error and "co_changes" in error
    assert not (repo / ".git/hooks/post-commit").exists()


def test_seed_reset_preserves_unsafe_directory_and_repo_root(tmp_path, capsys):
    marker = tmp_path / "important.txt"
    marker.write_text("keep")
    args = ["seed-demo", "--db", str(tmp_path), "--reset"]
    assert cli.main(args) == 1
    assert marker.read_text() == "keep"
    # Even a genuine Relate store must survive when it is the worktree root.
    store = tmp_path / "root"
    with Board.open(store) as board:
        board.register_agent("existing")
    init_repo(store)
    assert cli.main(["seed-demo", "--db", str(store), "--reset"]) == 1
    assert "Refusing to reset" in capsys.readouterr().err
    with Board.open(store, read_only=True) as board:
        assert board.board_snapshot()["agents"][0]["name"] == "existing"


def test_co_changes_mcp_tool(repo, capsys):
    assert cli.main(["quickstart", str(repo)]) == 0
    capsys.readouterr()

    async def exercise():
        mcp, worker = create_server(repo / DEFAULT_STORE_PATH)
        worker.start()
        try:
            tool, = [t for t in await mcp.list_tools() if t.name == "co_changes"]
            assert "before editing" in tool.description
            result = await mcp.call_tool("co_changes", {"path": "a.py"})
            assert "b.py" in str(result)
        finally:
            worker.close()

    asyncio.run(exercise())


def test_history_import_ignores_the_committed_board_store(tmp_path: Path) -> None:
    import subprocess as sp

    from agentboard.hooks import import_git_history
    from agentboard.store import Board

    repo = tmp_path / "r"
    repo.mkdir()
    sp.run(["git", "init", "-q"], cwd=repo, check=True)
    for i in range(2):
        (repo / ".agentboard").mkdir(exist_ok=True)
        (repo / ".agentboard" / "graph.json").write_text(str(i))
        (repo / "a.py").write_text(str(i))
        sp.run(["git", "add", "-A"], cwd=repo, check=True)
        sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", f"c{i}"], cwd=repo, check=True)
    (repo / ".agentboard" / "graph.json").write_text("only-store")
    sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "store only"], cwd=repo, check=True)
    with Board.open(tmp_path / "db") as board:
        counts = import_git_history(board, repo, 100, 30)
        assert counts == {"imported": 2, "files": 1, "skipped_bulk": 0}


def test_seed_reset_respects_existing_writer(tmp_path, capsys):
    store = tmp_path / "board"
    with Board.open(store) as writer:
        writer.register_agent("sentinel")
        writer.flush()
        assert cli.main(["seed-demo", "--reset", "--db", str(store)]) == 1
        assert "locked" in capsys.readouterr().err.lower()
        writer.register_agent("after-reset-attempt")
    with Board.open(store, read_only=True) as board:
        assert [a["name"] for a in board.board_snapshot()["agents"]] == ["after-reset-attempt", "sentinel"]


def test_quickstart_custom_store_command_selects_repository(repo, tmp_path, capsys):
    import shlex

    store = tmp_path / "outside store"
    assert cli.main(["quickstart", str(repo), "--db", str(store), "--json"]) == 0
    cmd = shlex.split(json.loads(capsys.readouterr().out)["serve"])
    args = cli.build_parser().parse_args(cmd[1:])
    assert args.repo == repo and Path(args.db) == store
