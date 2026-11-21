"""Tests for AgentBoard git hook integration (tag parsing, claim inference, chaining, direct & MCP paths)."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from agentboard.cli import main as cli_main
from agentboard.hooks import (
    CHAINED_HOOK_NAME,
    infer_task_id_from_snapshot,
    install_post_commit_hook,
    normalize_mcp_url,
    parse_task_id_from_message,
    run_post_commit,
)
from agentboard.server import create_server
from agentboard.store import Board


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "agent@example.test"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Agent Test"], cwd=str(repo), check=True)


def _git_commit(repo: Path, files: dict[str, str], message: str, env: dict[str, str] | None = None) -> str:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=str(repo), check=True)
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=str(repo), env=run_env, check=True)
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_parse_task_id_from_message() -> None:
    assert parse_task_id_from_message("feat: add endpoint [T-3]") == "T-3"
    assert parse_task_id_from_message("[T-42] fix auth middleware") == "T-42"
    assert parse_task_id_from_message("refactor db layer\n\nTask: T-7") == "T-7"
    assert parse_task_id_from_message("wip\n\ntask: t-19\n") == "T-19"
    assert parse_task_id_from_message("feat: [T-abc123] custom id") == "T-abc123"
    assert parse_task_id_from_message("chore: format code without tag") is None
    assert parse_task_id_from_message("") is None

    assert normalize_mcp_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765/mcp"
    assert normalize_mcp_url("http://127.0.0.1:8765/") == "http://127.0.0.1:8765/mcp"
    assert normalize_mcp_url("http://127.0.0.1:8765/mcp") == "http://127.0.0.1:8765/mcp"


def test_infer_task_id_tag_and_claim_based() -> None:
    snapshot = {
        "tasks": [
            {"id": "T-1", "title": "Done task", "status": "done", "assigned_to": "claude"},
            {"id": "T-3", "title": "Active API task", "status": "in_progress", "assigned_to": "claude"},
            {"id": "T-4", "title": "Frontend task", "status": "in_progress", "assigned_to": "codex"},
            {"id": "T-5", "title": "Todo task", "status": "todo", "assigned_to": None},
        ],
        "claims": [
            {"agent": "claude", "path": "backend/todos.py", "task_id": "T-3"},
            {"agent": "codex", "path": "frontend/App.tsx", "task_id": "T-4"},
        ],
    }

    # Explicit tag wins even if changed files belong to another agent's claim
    assert (
        infer_task_id_from_snapshot(snapshot, "fix ui [T-5]", ["backend/todos.py"]) == "T-5"
    )
    assert (
        infer_task_id_from_snapshot(snapshot, "fix ui\n\nTask: T-4", ["backend/todos.py"]) == "T-4"
    )

    # Single in-progress task whose agent holds CLAIMS on any changed file
    assert (
        infer_task_id_from_snapshot(snapshot, "wip: update handler", ["backend/todos.py", "README.md"])
        == "T-3"
    )

    # Ambiguous: changed files claimed by two different agents with different in-progress tasks
    assert (
        infer_task_id_from_snapshot(
            snapshot,
            "chore: touch both",
            ["backend/todos.py", "frontend/App.tsx"],
        )
        is None
    )

    # Unclaimed file -> None
    assert infer_task_id_from_snapshot(snapshot, "docs: update readme", ["README.md"]) is None


def test_hook_install_idempotent_and_chains_existing_hook(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    board_path = repo / ".agentboard" / "board"

    with Board.open(board_path) as board:
        board.plan_tasks(
            [{"id": "T-3", "title": "Build API", "status": "in_progress", "assigned_to": "claude"}]
        )
        board.claim_files("claude", ["src/api.py"], task_id="T-3", ttl_minutes=60)
        board.flush()

    # Create a pre-existing post-commit hook that writes a marker file
    marker_file = tmp_path / "existing_hook_ran.txt"
    existing_hook = repo / ".git" / "hooks" / "post-commit"
    existing_hook.write_text(
        f"#!/usr/bin/env sh\necho 'chained-ok' > {marker_file}\n",
        encoding="utf-8",
    )
    existing_hook.chmod(0o755)

    # First install chains existing hook
    res1 = install_post_commit_hook(repo_path=repo)
    assert res1["chained"] is True
    assert res1["already_installed"] is False
    assert (repo / ".git" / "hooks" / CHAINED_HOOK_NAME).exists()

    # Second install is idempotent and preserves chained hook
    res2 = install_post_commit_hook(repo_path=repo)
    assert res2["chained"] is True
    assert res2["already_installed"] is True
    assert "chained-ok" in (repo / ".git" / "hooks" / CHAINED_HOOK_NAME).read_text(encoding="utf-8")

    # Actually run `git commit` with AGENTBOARD_URL pointing to an unused port (direct fallback)
    dead_port = _free_port()
    sha = _git_commit(
        repo,
        {"src/api.py": "print('hello')\n"},
        "wip: implement handler",
        env={"AGENTBOARD_URL": f"http://127.0.0.1:{dead_port}"},
    )

    # Both the pre-existing hook AND AgentBoard recorded the commit!
    assert marker_file.read_text(encoding="utf-8").strip() == "chained-ok"
    with Board.open(board_path, read_only=True) as board:
        snap = board.board_snapshot()
        assert len(snap["commits"]) == 1
        assert snap["commits"][0]["sha"] == sha
        assert snap["commits"][0]["task_id"] == "T-3"
        assert snap["commits"][0]["files"] == ["src/api.py"]


def test_post_commit_direct_path_in_temp_git_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    board_path = repo / ".agentboard" / "board"

    with Board.open(board_path) as board:
        board.plan_tasks(
            [
                {"id": "T-1", "title": "Setup", "status": "todo"},
                {"id": "T-2", "title": "API", "status": "in_progress", "assigned_to": "claude"},
            ]
        )
        board.claim_files("claude", ["api.py"], task_id="T-2", ttl_minutes=60)
        board.flush()

    dead_url = f"http://127.0.0.1:{_free_port()}"

    # 1. Commit with explicit [T-1] tag on initial commit (--root handled)
    sha1 = _git_commit(repo, {"init.py": "x = 1\n"}, "feat: initial setup [T-1]")
    rec1 = run_post_commit(repo_path=repo, server_url=dead_url)
    assert rec1["via"] == "direct"
    assert rec1["sha"] == sha1
    assert rec1["task_id"] == "T-1"
    assert rec1["files"] == ["init.py"]

    # 2. Commit without tag -> inferred from claude's active claim on api.py -> T-2
    sha2 = _git_commit(repo, {"api.py": "def get(): pass\n"}, "feat: add get endpoint")
    rec2 = run_post_commit(repo_path=repo, server_url=dead_url)
    assert rec2["via"] == "direct"
    assert rec2["sha"] == sha2
    assert rec2["task_id"] == "T-2"
    assert rec2["files"] == ["api.py"]

    # Verify CLI subcommand `hook install` and `hook post-commit`
    assert cli_main(["hook", "install", "--repo", str(repo)]) == 0
    assert (
        cli_main(["hook", "post-commit", "--repo", str(repo), "--url", dead_url]) == 0
    )


def test_post_commit_via_running_mcp_server(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = tmp_path / "server_board"

    mcp, worker = create_server(store)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, host="127.0.0.1")
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "uvicorn failed to start"

        # Seed task and claim through the worker thread (server owns the store)
        worker.call(
            "plan_tasks",
            [{"id": "T-9", "title": "Server-owned task", "status": "in_progress", "assigned_to": "codex"}],
        )
        worker.call("claim_files", "codex", ["worker.py"], task_id="T-9", ttl_minutes=60)

        sha = _git_commit(repo, {"worker.py": "ok = True\n"}, "feat: implement worker")
        # Call post-commit pointing at running server (WITHOUT touching store directly)
        rec = run_post_commit(
            repo_path=repo,
            store_path=tmp_path / "should_not_be_opened",
            server_url=f"http://127.0.0.1:{port}",
        )
        assert rec["via"] == "mcp"
        assert rec["sha"] == sha
        assert rec["task_id"] == "T-9"
        assert rec["files"] == ["worker.py"]
        assert not (tmp_path / "should_not_be_opened").exists()

        snap = worker.call("board_snapshot")
        assert len(snap["commits"]) == 1
        assert snap["commits"][0]["sha"] == sha
        assert snap["commits"][0]["task_id"] == "T-9"
    finally:
        server.should_exit = True
        t.join(timeout=5.0)
        worker.close()
