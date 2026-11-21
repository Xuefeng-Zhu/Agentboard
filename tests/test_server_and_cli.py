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


def test_mcp_server_tools_and_query(tmp_path: Path) -> None:
    store = tmp_path / "board"

    async def _exercise() -> None:
        mcp, worker = create_server(store)
        worker.start()
        try:
            tools = await mcp.list_tools()
            tool_names = {t.name for t in tools}
            expected = {
                "register_agent",
                "plan_tasks",
                "take_task",
                "claim_files",
                "release",
                "log_decision",
                "why",
                "recall_decisions",
                "whats_blocking_me",
                "handoff",
                "complete_task",
                "record_commit",
                "board_snapshot",
                "query",
            }
            assert expected.issubset(tool_names)

            await mcp.call_tool("register_agent", {"agent": "claude"})
            await mcp.call_tool(
                "plan_tasks",
                {"tasks": [{"id": "T-1", "title": "MCP task", "touches": ["app.py"]}]},
            )
            await mcp.call_tool("take_task", {"agent": "claude", "task_id": "T-1"})
            await mcp.call_tool(
                "claim_files",
                {"agent": "claude", "paths": ["app.py"], "task_id": "T-1", "ttl_minutes": 15},
            )
            q_result = await mcp.call_tool(
                "query",
                {"cypher": "MATCH (t:Task) RETURN t.id AS id, t.status AS status", "limit": 10},
            )
            # MCPServer.call_tool returns a CallToolResult or content tuple depending on mcp version
            text = str(q_result)
            assert "T-1" in text
            assert "in_progress" in text
        finally:
            worker.close()

    asyncio.run(_exercise())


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

    assert cli_main(["status", "--db", str(store), "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert len(snap["agents"]) == 3
    assert len(snap["tasks"]) == 8
    assert len(snap["decisions"]) == 4
    assert len(snap["commits"]) == 3
    assert any(not d["active"] for d in snap["decisions"])

    # Re-running seed-demo is idempotent
    assert cli_main(["seed-demo", "--db", str(store)]) == 0


def test_streamable_http_server_smoke(tmp_path: Path) -> None:
    """Verify the MCP streamable-HTTP ASGI app boots and answers initialize + tool calls."""
    import http.client
    import socket
    import time
    import uvicorn

    store = tmp_path / "board"
    mcp, worker = create_server(store)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, host="127.0.0.1")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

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
    finally:
        server.should_exit = True
        t.join(timeout=5.0)
        worker.close()
