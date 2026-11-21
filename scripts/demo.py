#!/usr/bin/env python3
"""End-to-end 3-agent MCP HTTP demo for AgentBoard.

Starts `agentboard serve` in a subprocess on a temporary copy of `.agentboard/board`,
connects three independent MCP streamable-HTTP clients (claude, codex, gemini),
and walks through 5 real coordination scenarios with compact, colored output.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agentboard.cli import seed_demo_board
from agentboard.store import Board

# ANSI colors (readable on dark and light terminals)
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"

AGENT_COLORS = {
    "claude": MAGENTA,
    "codex": CYAN,
    "gemini": YELLOW,
}


def _badge(agent: str) -> str:
    color = AGENT_COLORS.get(agent, BLUE)
    return f"{BOLD}{color}[{agent}]{RESET}"


def _header(step: int, title: str) -> None:
    print(f"\n{BOLD}{BLUE}━━ Step {step}: {title} ━━{RESET}")


def _req(agent: str, tool: str, args: dict[str, Any]) -> None:
    compact = json.dumps(args, ensure_ascii=False)
    print(f"  {_badge(agent)} {DIM}MCP →{RESET} {BOLD}{tool}{RESET}({compact})")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(host: str, port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"AgentBoard server did not become ready on {host}:{port} within {timeout}s")


def _extract_json(result: Any) -> Any:
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and "result" in structured and len(structured) == 1:
            return structured["result"]
        return structured
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
    return None


async def _connect_agent(
    stack: AsyncExitStack,
    mcp_url: str,
) -> ClientSession:
    http_client = await stack.enter_async_context(
        httpx2.AsyncClient(
            trust_env=False,
            timeout=httpx2.Timeout(connect=3.0, read=10.0, write=10.0, pool=10.0),
        )
    )
    streams = await stack.enter_async_context(
        streamable_http_client(mcp_url, http_client=http_client)
    )
    session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
    await session.initialize()
    return session


async def _call(session: ClientSession, tool: str, args: dict[str, Any]) -> Any:
    res = await session.call_tool(tool, args)
    if getattr(res, "isError", False):
        raise RuntimeError(f"Tool {tool} returned error: {res}")
    return _extract_json(res)


async def run_demo_scenario(mcp_url: str) -> None:
    async with AsyncExitStack() as shared_stack:
        codex = await _connect_agent(shared_stack, mcp_url)
        gemini = await _connect_agent(shared_stack, mcp_url)

        async with AsyncExitStack() as claude_stack:
            claude = await _connect_agent(claude_stack, mcp_url)

            print(
                f"  {GREEN}✓{RESET} Connected 3 MCP HTTP clients: "
                f"{_badge('claude')}, {_badge('codex')}, {_badge('gemini')} → {DIM}{mcp_url}{RESET}"
            )

            # Step 1: Codex tries to claim a file Claude holds -> conflict + alternatives
            _header(1, "File claim conflict + alternative task suggestions")
            claim_args = {
                "agent": "codex",
                "paths": ["backend/api/todos.py"],
                "task_id": "T-4",
            }
            _req("codex", "claim_files", claim_args)
            claim_res = await _call(codex, "claim_files", claim_args)
            assert claim_res["conflict"] is True and claim_res["granted"] is False
            print(
                f"  {RED}{BOLD}✗ CONFLICT:{RESET} {BOLD}backend/api/todos.py{RESET} "
                f"is held by {_badge(claim_res['holder'])} on {BOLD}{claim_res['task_id']}{RESET} "
                f"({claim_res['task_title']})"
            )
            alts = claim_res.get("alternatives", [])
            alt_summary = ", ".join(f"{a['id']} ({a['title']})" for a in alts)
            print(f"  {GREEN}↳ Unblocked alternatives:{RESET} {alt_summary}")

            # Step 2: Gemini asks whats_blocking_me
            _header(2, "Dependency traversal: whats_blocking_me")
            block_args = {"agent": "gemini"}
            _req("gemini", "whats_blocking_me", block_args)
            block_res = await _call(gemini, "whats_blocking_me", block_args)
            deepest = block_res.get("deepest_blockers", [])
            for b in deepest:
                owner = b["assigned_to"] or f"{YELLOW}unassigned{RESET}"
                print(
                    f"  {YELLOW}⛔ Blocker {BOLD}{b['id']}{RESET}: {b['title']} "
                    f"{DIM}[status={b['status']}, owner={owner}, depth={b['depth']}, blocks={b['blocks']}]{RESET}"
                )

            # Step 3: Claude logs an architectural decision (embedded in Relate vector index)
            _header(3, "Log architectural decision (auto-embedded in Relate vector index)")
            dec_args = {
                "agent": "claude",
                "summary": "Do not cache todos in process memory; use Redis or DB query cache",
                "rationale": (
                    "In-memory caching drifts across uvicorn workers and breaks optimistic UI "
                    "consistency after writes; use Redis with TTL invalidation if caching is needed."
                ),
                "about_paths": ["backend/api/todos.py", "backend/db.py"],
                "about_task": "T-3",
            }
            _req("claude", "log_decision", {
                "agent": dec_args["agent"],
                "summary": dec_args["summary"],
                "about_paths": dec_args["about_paths"],
                "about_task": dec_args["about_task"],
            })
            dec_res = await _call(claude, "log_decision", dec_args)
            print(
                f"  {GREEN}✓ Recorded {BOLD}{dec_res['id']}{RESET} by {_badge('claude')} "
                f"{DIM}about={dec_res['about_paths']} task={dec_res['about_task']}{RESET}"
            )

            # Step 4: Codex calls recall_decisions("should we cache in memory?")
            _header(4, "Semantic recall + 1-hop graph expansion (native Relate SEARCH)")
            recall_args = {"query": "should we cache in memory?", "k": 3}
            _req("codex", "recall_decisions", recall_args)
            recall_res = await _call(codex, "recall_decisions", recall_args)
            print(
                f"  {DIM}backend={recall_res['backend']} embedder={recall_res['embedder']}{RESET}"
            )
            for rank, item in enumerate(recall_res.get("results", []), start=1):
                status_tag = (
                    f"{GREEN}ACTIVE{RESET}"
                    if item["active"]
                    else f"{RED}SUPERSEDED by {','.join(item['superseded_by'])}{RESET}"
                )
                shas = [c["sha"][:7] for c in item.get("commits", [])]
                print(
                    f"  {BOLD}#{rank}{RESET} {CYAN}score={item['score']:.4f}{RESET} "
                    f"{BOLD}{item['id']}{RESET} [{status_tag}] ({item['agent']}): {item['summary']}"
                )
                print(
                    f"      {DIM}files={item['about_paths']} tasks={item['about_tasks']} commits={shas}{RESET}"
                )

        # Step 5: Claude dies (inner stack exited) -> Codex calls handoff to take over
        _header(5, "Agent failure & handoff context transfer")
        print(f"  {RED}✖ {_badge('claude')} {RED}session disconnected (context limit / crash){RESET}")
        handoff_args = {
            "from_agent": "claude",
            "to_agent": "codex",
            "note": "Claude disconnected mid-task; Codex taking over T-3 endpoints",
        }
        _req("codex", "handoff", handoff_args)
        handoff_res = await _call(codex, "handoff", handoff_args)
        tasks_str = ", ".join(f"{t['id']} ({t['title']})" for t in handoff_res["open_tasks"])
        claims_str = ", ".join(c["path"] for c in handoff_res["claimed_files"])
        active_decs = [d["id"] for d in handoff_res["recent_decisions"]]
        rejected_decs = [
            f"{d['id']} (superseded by {','.join(d['superseded_by'])})"
            for d in handoff_res["rejected_decisions"]
        ]
        print(f"  {GREEN}✓ Transferred tasks:{RESET}  {tasks_str}")
        print(f"  {GREEN}✓ Transferred claims:{RESET} {claims_str}")
        print(f"  {GREEN}✓ Active decisions:{RESET}   {active_decs}")
        print(f"  {YELLOW}↳ Rejected history:{RESET}  {rejected_decs}")


def main() -> int:
    started = time.monotonic()
    repo_root = Path(__file__).resolve().parent.parent
    source_board = repo_root / ".agentboard" / "board"

    print(f"{BOLD}{BLUE}╔══════════════════════════════════════════════════════════════╗{RESET}")
    print(f"{BOLD}{BLUE}║          AgentBoard — Multi-Agent MCP Live Demo             ║{RESET}")
    print(f"{BOLD}{BLUE}╚══════════════════════════════════════════════════════════════╝{RESET}")

    with tempfile.TemporaryDirectory(prefix="agentboard-demo-") as tmp_dir:
        tmp_board = Path(tmp_dir) / "board"
        if source_board.exists():
            shutil.copytree(source_board, tmp_board)
            # Ensure claims in the temp copy are fresh if running against an older board
            with Board.open(tmp_board) as board:
                if not board.board_snapshot()["claims"]:
                    seed_demo_board(board)
                    board.flush()
        else:
            with Board.open(tmp_board) as board:
                seed_demo_board(board)
                board.flush()

        port = _free_port()
        mcp_url = f"http://127.0.0.1:{port}/mcp"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agentboard.cli",
                "serve",
                "--db",
                str(tmp_board),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            _wait_for_port("127.0.0.1", port, timeout=10.0)
            asyncio.run(run_demo_scenario(mcp_url))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)

    elapsed = time.monotonic() - started
    print(f"\n{GREEN}{BOLD}✓ Demo completed cleanly in {elapsed:.2f}s{RESET}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
