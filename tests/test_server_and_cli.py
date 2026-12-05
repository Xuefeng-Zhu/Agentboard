"""Tests for DBWorker thread affinity, MCP server tools, and CLI commands."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from agentboard.cli import main as cli_main
from agentboard.db_thread import DBWorker
from agentboard.server import create_server
from agentboard.store import Board


def test_db_worker_owns_connection_on_dedicated_thread(tmp_path: Path) -> None:
    store = tmp_path / "board"
    caller_tid = threading.get_ident()

    async def _exercise() -> None:
        async with DBWorker(store) as worker:
            assert worker.thread_id is not None
            assert worker.thread_id != caller_tid

            # Run concurrent async calls from the event loop; all serialize onto DB thread.
            res1, res2 = await asyncio.gather(
                worker.acall("register_agent", "claude"),
                worker.acall("register_agent", "codex"),
            )
            assert res1 == {"name": "claude"}
            assert res2 == {"name": "codex"}

            exec_tid = await worker.acall(lambda _board: threading.get_ident())
            assert exec_tid == worker.thread_id

    asyncio.run(_exercise())


def test_read_only_worker_sees_later_writer_commits(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as writer, DBWorker(store, read_only=True) as viewer:
        assert viewer.call("board_snapshot")["agents"] == []
        writer.register_agent("late-arrival")
        assert [a["name"] for a in viewer.call("board_snapshot")["agents"]] == ["late-arrival"]
        with pytest.raises(RuntimeError, match="read-only"):
            viewer.call("register_agent", "refused")


def test_read_profile_registers_only_lookups(monkeypatch):
    monkeypatch.setenv("AGENTBOARD_TOOL_PROFILE", "read")
    monkeypatch.delenv("AGENTBOARD_V3", raising=False)
    mcp, worker = create_server(":memory:")
    assert {t.name for t in asyncio.run(mcp.list_tools())} == {
        "recall_decisions", "why", "impact", "code_path", "co_changes", "query", "locate", "outline",
    }
    with worker:
        result = asyncio.run(mcp.call_tool("impact", {"path_or_symbol": "app.py", "agent": "reader"}))
        assert not result.is_error
        assert worker.call("board_snapshot")["agents"] == []


def test_serve_tool_profile_overrides_environment(monkeypatch):
    from agentboard.server import MCPServer

    monkeypatch.setenv("AGENTBOARD_TOOL_PROFILE", "read")

    def check_tools(server, **kwargs):
        assert "register_agent" in {t.name for t in asyncio.run(server.list_tools())}

    monkeypatch.setattr(MCPServer, "run", check_tools)
    assert cli_main(["serve", "--tool-profile", "full"]) == 0


def test_mcp_server_tools_and_query(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AGENTBOARD_V3", raising=False)
    store = tmp_path / "board"

    async def _exercise() -> None:
        mcp, worker = create_server(store)
        worker.start()
        try:
            tools = await mcp.list_tools()
            for tool in tools:
                if tool.name in {"recall_decisions", "why", "query", "locate", "outline"}:
                    assert "outputSchema" not in tool.model_dump(by_alias=True, exclude_none=True)
            tool_names = {t.name for t in tools}
            expected = {
                "register_agent",
                "heartbeat",
                "reclaim_stale",
                "plan_tasks",
                "take_task",
                "take_next",
                "claim_files",
                "declare_interface",
                "contract_conflicts",
                "release",
                "log_decision",
                "why",
                "index_code",
                "impact",
                "code_path",
                "locate",
                "outline",
                "co_changes",
                "recall_decisions",
                "whats_blocking_me",
                "handoff",
                "complete_task",
                "record_commit",
                "board_snapshot",
                "query",
            }
            assert expected == tool_names

            await mcp.call_tool("register_agent", {"agent": "claude"})
            assert "last_seen" in str(await mcp.call_tool("heartbeat", {"agent": "claude"}))
            assert "reclaimed" in str(await mcp.call_tool("reclaim_stale", {"agent": "claude"}))
            await mcp.call_tool(
                "plan_tasks",
                {"tasks": [{"id": "T-1", "title": "MCP task", "touches": ["app.py"]}]},
            )
            result = await mcp.call_tool("take_next", {"agent": "claude"})
            assert "claimed_files" in str(result)
            assert "app.py" in str(result)
            declaration = await mcp.call_tool("declare_interface", {
                "agent": "claude", "task_id": "T-1", "interface": "load()", "requires": ["items[]"],
            })
            assert "no_provider" in str(declaration)
            conflicts = await mcp.call_tool("contract_conflicts", {"interface": "load()"})
            assert "items[]" in str(conflicts)
            await mcp.call_tool("take_task", {"agent": "claude", "task_id": "T-1"})
            await mcp.call_tool(
                "claim_files",
                {"agent": "claude", "paths": ["app.py"], "task_id": "T-1", "ttl_minutes": 15},
            )
            q_result = await mcp.call_tool(
                "query",
                {"cypher": "MATCH (t:Task) RETURN t.id AS id, t.status AS status", "limit": 10},
            )
            assert q_result.structured_content is None
            block, = q_result.content
            payload = json.loads(block.text)
            assert block.text == json.dumps(payload, separators=(",", ":"))
            assert payload == {"rows": [{"id": "T-1", "status": "in_progress"}],
                               "columns": ["id", "status"], "row_count": 1, "limit": 10, "truncated": False}
        finally:
            worker.close()

    asyncio.run(_exercise())


def test_mcp_recall_compacts_decisions_after_ranking(tmp_path: Path) -> None:
    paths = [f"src/package/module_{i:03}.py" for i in range(200)]
    rationale = "Consumers import these modules directly. " * 30
    query = {"query": "module imports"}
    mcp, worker = create_server(tmp_path / "board")
    with worker:
        worker.call("log_decision", "dev", "Old layout", "One module", decision_id="old")
        worker.call("log_decision", "dev", "Keep module imports stable", rationale,
                    about_paths=paths, decision_id="current", supersedes="old")
        for i in range(7):
            worker.call("record_commit", f"{i:040x}", "Update imports. " * 100, [paths[0]])

        result = asyncio.run(mcp.call_tool("recall_decisions", query))
        assert result.structured_content is None
        block, = result.content
        compact = json.loads(block.text)
        full = worker.call("recall_decisions", **query)

    assert {row["id"] for row in full["results"]} == {"current", "old"}
    assert [row["id"] for row in compact["results"]] == [row["id"] for row in full["results"]]
    for preview, original in zip(compact["results"], full["results"], strict=True):
        for key in ("id", "summary", "score"):
            assert preview[key] == original[key]
        assert "agent" not in preview and "created_at" not in preview and "commits" not in preview
        assert preview["about_paths"] == original["about_paths"][:3]
        if len(original["about_paths"]) > 3:
            assert preview["about_paths_total"] == len(original["about_paths"])
        assert preview.get("commits_total", 0) == len(original["commits"])
        assert preview.get("superseded", False) == (not original["active"])
        if preview["id"] == "current":
            assert original["about_paths"] == paths
            assert original["rationale"] == rationale
            assert len(original["commits"]) == 7
            assert preview["rationale"] == rationale[:399] + "…"
            assert len(json.dumps(preview).encode("utf-8")) < 800
        else:
            assert preview["rationale"] == "One module"


def test_read_profile_why_keeps_decision_history_and_bounds_previews(tmp_path: Path) -> None:
    store = tmp_path / "board"
    path = "src/api.py"
    paths = [f"lib/module_{i}.py" for i in range(8)]
    rationale = "Keep the public API stable. " * 30
    subject = "Update the public API " * 8
    shas = [str(i) * 40 for i in range(7)]
    with Board.open(store) as board:
        board.log_decision("dev", "Old API", rationale, about_paths=[path], decision_id="old")
        for i in range(5):
            board.log_decision("dev", f"Use v{i}", "Already deployed", about_paths=[path],
                               decision_id=f"new-{i}", supersedes="old")
        board.log_decision("dev", "Shared API helpers", rationale, about_paths=paths, decision_id="helpers")
        for i, sha in enumerate(shas):
            board.record_commit(sha, subject + "\n\ncommit body" if i < 6 else "", [path])

    mcp, worker = create_server(store, read_only=True, tool_profile="read")
    with worker:
        result = asyncio.run(mcp.call_tool("why", {"path": path}))
        full = worker.call("why", path)

    assert not result.is_error and result.structured_content is None
    block, = result.content
    compact = json.loads(block.text)
    assert block.text == json.dumps(compact, separators=(",", ":"), ensure_ascii=False)
    assert [d["id"] for d in compact["decisions"]] == [d["id"] for d in full["decisions"]]
    old, *replacements = compact["decisions"]
    assert old == {"id": "old", "summary": "Old API", "rationale": rationale[:399] + "…",
                   "active": False, "superseded_by": [f"new-{i}" for i in range(5)]}
    assert all(d["active"] and d["supersedes"] == ["old"] for d in replacements)
    related, = compact["related"]
    assert related["about_paths"] == paths[:3] and related["about_paths_total"] == len(paths)
    assert compact["commits_total"] == len(shas)
    assert compact["commits"] == [
        {"sha": sha[:12], "message": subject[:120] if sha != shas[-1] else ""} for sha in shas[-5:]
    ]
    assert full["decisions"][0]["rationale"] == rationale
    assert full["commits"][0]["message"].endswith("commit body")
    assert full["related"][0]["about_paths"] == paths


def test_cli_init_seed_and_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = tmp_path / "board"

    assert cli_main(["init", "--db", str(store)]) == 0
    assert (store / "graph.json").exists()

    assert cli_main(["seed-demo", "--db", str(store)]) == 0
    capsys.readouterr()

    assert cli_main(["status", "--db", str(store)]) == 0
    out = capsys.readouterr().out
    assert "claude" in out
    assert "codex" in out
    assert "gemini" in out
    assert "SUPERSEDED" in out
    assert "(live) last_seen=" in out

    assert cli_main(["status", "--db", str(store), "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert len(snap["agents"]) == 3
    assert len(snap["tasks"]) == 8
    assert len(snap["decisions"]) == 4
    assert len(snap["commits"]) == 3
    assert any(not d["active"] for d in snap["decisions"])

    # Re-running seed-demo is idempotent
    assert cli_main(["seed-demo", "--db", str(store)]) == 0


def test_cli_next(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks([{"id": "T-1", "title": "CLI task", "files": ["cli.py"]}])
    assert cli_main(["next", "--agent", "codex", "--db", str(store)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["task"]["id"] == "T-1"
    assert result["claimed_files"] == ["cli.py"]
    with Board.open(store, read_only=True) as board:
        assert board.board_snapshot()["claims"][0]["agent"] == "codex"


def test_streamable_http_server_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify the MCP streamable-HTTP ASGI app boots and answers initialize + tool calls."""
    import http.client
    import socket
    import time
    import uvicorn

    store = tmp_path / "board"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    mcp, worker = create_server(store, advertise_url=f"http://127.0.0.1:{port}/mcp")
    app = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, host="127.0.0.1")

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "uvicorn failed to start"

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0.1"},
                },
            }
        )
        conn.request("POST", "/mcp", body=payload, headers=headers)
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert body["result"]["serverInfo"]["name"] == "agentboard"

        session_id = resp.getheader("mcp-session-id")
        if session_id:
            headers["mcp-session-id"] = session_id

        # Send initialized notification + call register_agent over streamable HTTP
        conn.request(
            "POST",
            "/mcp",
            body=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            headers=headers,
        )
        notif_resp = conn.getresponse()
        notif_resp.read()
        assert notif_resp.status in (200, 202)

        conn.request(
            "POST",
            "/mcp",
            body=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "register_agent", "arguments": {"agent": "http-agent"}},
                }
            ),
            headers=headers,
        )
        call_resp = conn.getresponse()
        call_body = json.loads(call_resp.read().decode("utf-8"))
        assert call_resp.status == 200
        assert "http-agent" in json.dumps(call_body)
        conn.close()

        worker.call("plan_tasks", [{"id": "T-live", "title": "Live CLI task"}])
        assert cli_main(["next", "--agent", "codex", "--db", str(store)]) == 0
        assert json.loads(capsys.readouterr().out)["task"]["id"] == "T-live"
    finally:
        server.should_exit = True
        t.join(timeout=5.0)
        worker.close()


def test_cli_reports_missing_inputs(tmp_path, capsys):
    for args in (
        ["index", "--repo", str(tmp_path)],
        ["status", "--db", str(tmp_path / "missing")],
        ["impact", "missing", "--db", str(tmp_path / "missing")],
        ["path", "a", "b", "--db", str(tmp_path / "missing")],
    ):
        assert cli_main([*args, "--json"]) == 1
        assert json.loads(capsys.readouterr().out)["error"]
    assert cli_main(["hook", "install", "--repo", str(tmp_path)]) == 1
    assert "git" in capsys.readouterr().err


def test_cli_rejects_mismatched_live_store_and_repo(tmp_path, monkeypatch, capsys):
    import subprocess
    from agentboard import cli

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    store = tmp_path / "store"
    monkeypatch.setattr(cli, "read_server_url", lambda _: "http://127.0.0.1:8790/mcp")
    monkeypatch.setattr(cli, "server_store", lambda *args, **kw: {
        "abs_path": str(store), "repo": str(tmp_path / "elsewhere"), "read_only": False,
    })
    assert cli_main(["index", "--repo", str(tmp_path), "--db", str(store), "--json"]) == 1
    assert str(tmp_path) in json.loads(capsys.readouterr().out)["error"]
    assert cli_main(["dashboard", "--db", str(tmp_path / "other")]) == 1
    assert "different store" in capsys.readouterr().err


def test_serve_lease_flag_reaches_writer(tmp_path, monkeypatch):
    from agentboard import server

    store = tmp_path / "board"
    create = server.create_server

    def check_worker(*args, **kwargs):
        mcp, worker = create(*args, **kwargs)
        with worker:
            assert worker.call(lambda board: board.lease_seconds) == 42
        return mcp, worker

    monkeypatch.setenv("AGENTBOARD_LEASE_SECONDS", "24")
    monkeypatch.setattr(server, "create_server", check_worker)
    monkeypatch.setattr(server.MCPServer, "run", lambda *args, **kwargs: None)
    assert cli_main(["serve", "--db", str(store), "--lease-seconds", "42"]) == 0
    with Board.open(store, read_only=True) as reader:
        assert reader.lease_seconds == 42
