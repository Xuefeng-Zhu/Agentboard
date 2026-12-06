#!/usr/bin/env python3
"""End-to-end 3-agent MCP HTTP demo for AgentBoard.

Starts `agentboard serve` in a subprocess on a temporary copy of `.agentboard/board`,
connects three independent MCP streamable-HTTP clients (claude, codex, gemini),
and walks through six scripted coordination scenarios with compact, colored output.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import deque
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

DEFAULT_STARTUP_TIMEOUT = 60.0


def add_startup_timeout(parser: argparse.ArgumentParser) -> None:
    def seconds(value: str) -> float:
        timeout = float(value)
        if not math.isfinite(timeout) or timeout <= 0:
            raise argparse.ArgumentTypeError("expected a positive, finite number of seconds")
        return timeout

    parser.add_argument(
        "--startup-timeout",
        metavar="SECONDS",
        type=seconds,
        default=os.getenv("AGENTBOARD_DEMO_STARTUP_TIMEOUT", DEFAULT_STARTUP_TIMEOUT),
        help="Seconds to wait for the server (default: AGENTBOARD_DEMO_STARTUP_TIMEOUT or 60).",
    )


def _badge(agent: str) -> str:
    color = AGENT_COLORS.get(agent, BLUE)
    return f"{BOLD}{color}[{agent}]{RESET}"


def _header(step: int, title: str) -> None:
    print(f"\n{BOLD}{BLUE}━━ Step {step}: {title} ━━{RESET}")


def _req(agent: str, tool: str, args: dict[str, Any]) -> None:
    compact = json.dumps(args, ensure_ascii=False)
    print(f"  {_badge(agent)} {DIM}MCP →{RESET} {BOLD}{tool}{RESET}({compact})")


def free_port(preferred: int | None = None) -> int:
    if preferred is not None:
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_port(host: str, port: int, proc: subprocess.Popen[str], timeout: float) -> None:
    started = time.monotonic()
    reported = False
    while True:
        code = proc.poll()
        if code is not None:
            raise RuntimeError(f"AgentBoard server exited with code {code} during startup")
        elapsed = time.monotonic() - started
        if elapsed >= 5 and not reported:
            print(f"waiting for AgentBoard server... ({int(elapsed)}s)", flush=True)
            reported = True
        remaining = timeout - elapsed
        if remaining <= 0:
            raise RuntimeError(f"Timed out after {timeout:g}s waiting for AgentBoard server on {host}:{port}")
        try:
            with socket.create_connection((host, port), timeout=min(0.2, remaining)):
                return
        except OSError:
            time.sleep(min(0.05, remaining))


def prepare_temp_board(source_board: Path, target_board: Path) -> Path:
    """Copy `.agentboard/board` into a temp directory and ensure demo claims are fresh."""
    if source_board.exists():
        shutil.copytree(source_board, target_board)
        with Board.open(target_board) as board:
            if not board.board_snapshot()["claims"]:
                seed_demo_board(board)
                board.flush()
    else:
        with Board.open(target_board) as board:
            seed_demo_board(board)
            board.flush()
    return target_board


def start_demo_server(
    board_path: Path,
    *,
    host: str = "127.0.0.1",
    port: int,
    timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> subprocess.Popen[str]:
    """Spawn `agentboard serve` against `board_path` and wait until it listens."""
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "agentboard.cli", "serve",
                "--db", str(board_path),
                "--host", host,
                "--port", str(port),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            wait_for_port(host, port, proc, timeout)
        except RuntimeError as exc:
            stop_demo_server(proc)
            log.seek(0)
            tail = "".join(deque(log, maxlen=40)).rstrip()
            raise RuntimeError(f"{exc}\nServer output (last 40 lines):\n{tail or '(no output)'}") from None
        except BaseException:
            stop_demo_server(proc)
            raise
        return proc


def stop_demo_server(proc: subprocess.Popen[str]) -> None:
    """Gracefully terminate a spawned demo server subprocess."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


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


async def connect_agent(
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


async def call_mcp(session: ClientSession, tool: str, args: dict[str, Any]) -> Any:
    res = await session.call_tool(tool, args)
    if getattr(res, "isError", False):
        raise RuntimeError(f"Tool {tool} returned error: {res}")
    return _extract_json(res)


async def _pause(seconds: float) -> None:
    if seconds > 0:
        await asyncio.sleep(seconds)


# ---- Importable scenario steps ----


async def step_claim_conflict(codex: ClientSession, *, verbose: bool = True) -> dict[str, Any]:
    """Step 1: Codex tries to claim a file Claude holds -> conflict + unblocked alternatives."""
    claim_args = {
        "agent": "codex",
        "paths": ["backend/api/todos.py"],
        "task_id": "T-4",
    }
    if verbose:
        _header(1, "File claim conflict + alternative task suggestions")
        _req("codex", "claim_files", claim_args)
    claim_res = await call_mcp(codex, "claim_files", claim_args)
    assert claim_res["conflict"] is True and claim_res["granted"] is False
    if verbose:
        print(
            f"  {RED}{BOLD}✗ CONFLICT:{RESET} {BOLD}backend/api/todos.py{RESET} "
            f"is held by {_badge(claim_res['holder'])} on {BOLD}{claim_res['task_id']}{RESET} "
            f"({claim_res['task_title']})",
            flush=True,
        )
        alts = claim_res.get("alternatives", [])
        alt_summary = ", ".join(f"{a['id']} ({a['title']})" for a in alts)
        print(f"  {GREEN}↳ Unblocked alternatives:{RESET} {alt_summary}", flush=True)
    return claim_res


async def step_whats_blocking_me(gemini: ClientSession, *, verbose: bool = True) -> dict[str, Any]:
    """Step 2: Gemini asks whats_blocking_me (multi-hop DEPENDS_ON traversal)."""
    block_args = {"agent": "gemini"}
    if verbose:
        _header(2, "Dependency traversal: whats_blocking_me")
        _req("gemini", "whats_blocking_me", block_args)
    block_res = await call_mcp(gemini, "whats_blocking_me", block_args)
    if verbose:
        for b in block_res.get("deepest_blockers", []):
            owner = b["assigned_to"] or f"{YELLOW}unassigned{RESET}"
            print(
                f"  {YELLOW}⛔ Blocker {BOLD}{b['id']}{RESET}: {b['title']} "
                f"{DIM}[status={b['status']}, owner={owner}, depth={b['depth']}, blocks={b['blocks']}]{RESET}",
                flush=True,
            )
    return block_res


async def step_log_decision(claude: ClientSession, *, verbose: bool = True) -> dict[str, Any]:
    """Step 3: Claude logs an architectural decision (auto-embedded in Relate vector index)."""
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
    if verbose:
        _header(3, "Log architectural decision (auto-embedded in Relate vector index)")
        _req(
            "claude",
            "log_decision",
            {
                "agent": dec_args["agent"],
                "summary": dec_args["summary"],
                "about_paths": dec_args["about_paths"],
                "about_task": dec_args["about_task"],
            },
        )
    dec_res = await call_mcp(claude, "log_decision", dec_args)
    if verbose:
        print(
            f"  {GREEN}✓ Recorded {BOLD}{dec_res['id']}{RESET} by {_badge('claude')} "
            f"{DIM}about={dec_res['about_paths']} task={dec_res['about_task']}{RESET}",
            flush=True,
        )
    return dec_res


async def step_recall_decisions(codex: ClientSession, *, verbose: bool = True) -> dict[str, Any]:
    """Step 4: Codex calls recall_decisions('should we cache in memory?')."""
    recall_args = {"query": "should we cache in memory?", "k": 3}
    if verbose:
        _header(4, "Semantic recall + 1-hop graph expansion (native Relate SEARCH)")
        _req("codex", "recall_decisions", recall_args)
    recall_res = await call_mcp(codex, "recall_decisions", recall_args)
    if verbose:
        for rank, item in enumerate(recall_res.get("results", []), start=1):
            superseded = item.get("superseded") or bool(item.get("superseded_by"))
            status_tag = (
                f"{RED}SUPERSEDED by {','.join(item.get('superseded_by', [])) or '?'}{RESET}"
                if superseded
                else f"{GREEN}ACTIVE{RESET}"
            )
            score = item.get("score")
            score_txt = f"score={score:.4f} " if isinstance(score, (int, float)) else ""
            print(
                f"  {BOLD}#{rank}{RESET} {CYAN}{score_txt}{RESET}"
                f"{BOLD}{item['id']}{RESET} [{status_tag}]: {item['summary']}",
                flush=True,
            )
            print(
                f"      {DIM}files={item.get('about_paths', [])} tasks={item.get('about_tasks', [])} "
                f"commits={item.get('commits_total', 0)}{RESET}",
                flush=True,
            )
    return recall_res


async def step_contract_conflict(claude: ClientSession, codex: ClientSession, hold: float) -> None:
    """Show the mismatch on the dashboard until the provider redeclares its fields."""
    _header(5, "Scripted contract mismatch and resolution")
    api = {"agent": "claude", "task_id": "T-3", "interface": "GET /api/todos"}
    ui = {"agent": "codex", "task_id": "T-4", "interface": "GET /api/todos"}
    provider = {**api, "provides": ["todos[]", "count"]}
    consumer = {**ui, "requires": ["items[]", "count"]}
    _req("claude", "declare_interface", provider)
    await call_mcp(claude, "declare_interface", provider)
    _req("codex", "declare_interface", consumer)
    declared = await call_mcp(codex, "declare_interface", consumer)
    conflict, = declared["conflicts"]
    assert conflict["status"] == "mismatch" and conflict["missing"] == ["items[]"]
    print(f"  {RED}T-4 requires items[] from T-3. Click the red dashed edge to inspect.{RESET}", flush=True)
    await _pause(hold)

    provider["provides"] = ["items[]", "count"]
    _req("claude", "declare_interface", provider)
    fixed = await call_mcp(claude, "declare_interface", provider)
    assert fixed["conflicts"] == [] and fixed["resolved_conflicts"] == [conflict]
    print(f"  {GREEN}T-3 now provides items[]. The conflict is cleared.{RESET}", flush=True)


async def step_handoff(codex: ClientSession, *, verbose: bool = True) -> dict[str, Any]:
    """Step 6: Claude disconnects -> Codex calls handoff to take over with full context."""
    handoff_args = {
        "from_agent": "claude",
        "to_agent": "codex",
        "note": "Claude disconnected mid-task; Codex taking over T-3 endpoints",
    }
    if verbose:
        _header(6, "Agent failure & handoff context transfer")
        print(
            f"  {RED}✖ {_badge('claude')} {RED}session disconnected (context limit / crash){RESET}",
            flush=True,
        )
        _req("codex", "handoff", handoff_args)
    handoff_res = await call_mcp(codex, "handoff", handoff_args)
    if verbose:
        tasks_str = ", ".join(f"{t['id']} ({t['title']})" for t in handoff_res["open_tasks"])
        claims_str = ", ".join(c["path"] for c in handoff_res["claimed_files"])
        active_decs = [d["id"] for d in handoff_res["recent_decisions"]]
        rejected_decs = [
            f"{d['id']} (superseded by {','.join(d['superseded_by'])})"
            for d in handoff_res["rejected_decisions"]
        ]
        print(f"  {GREEN}✓ Transferred tasks:{RESET}  {tasks_str}", flush=True)
        print(f"  {GREEN}✓ Transferred claims:{RESET} {claims_str}", flush=True)
        print(f"  {GREEN}✓ Active decisions:{RESET}   {active_decs}", flush=True)
        print(f"  {YELLOW}↳ Rejected history:{RESET}  {rejected_decs}", flush=True)
    return handoff_res


async def run_demo_scenario(mcp_url: str, *, step_delay: float = 0.0, dashboard: bool = False) -> None:
    async with AsyncExitStack() as shared_stack:
        codex = await connect_agent(shared_stack, mcp_url)
        gemini = await connect_agent(shared_stack, mcp_url)

        async with AsyncExitStack() as claude_stack:
            claude = await connect_agent(claude_stack, mcp_url)

            print(
                f"  {GREEN}✓{RESET} Connected 3 MCP HTTP clients: "
                f"{_badge('claude')}, {_badge('codex')}, {_badge('gemini')} → {DIM}{mcp_url}{RESET}",
                flush=True,
            )
            await _pause(step_delay)

            await step_claim_conflict(codex)
            await _pause(step_delay)

            await step_whats_blocking_me(gemini)
            await _pause(step_delay)

            await step_log_decision(claude)
            await _pause(step_delay)

            await step_recall_decisions(codex)
            await _pause(step_delay)

            # Allow at least two dashboard polls to render the mismatch before fixing it.
            await step_contract_conflict(claude, codex, max(step_delay, 2.5 if dashboard else 0))
            await _pause(step_delay)

        # Inner stack exited: Claude disconnected -> Codex takes over via handoff
        await step_handoff(codex)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the 3-agent AgentBoard live MCP demo.",
    )
    add_startup_timeout(parser)
    parser.add_argument(
        "--slow",
        action="store_true",
        help="Pause ~2.5s between steps for screen recordings.",
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="Print the live browser dashboard URL and keep the server running at the end until Ctrl-C.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Optional port to bind (defaults to 8765 with --dashboard if free, else ephemeral).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    step_delay = 2.5 if args.slow else 0.0
    started = time.monotonic()
    repo_root = Path(__file__).resolve().parent.parent
    source_board = repo_root / ".agentboard" / "board"

    print(f"{BOLD}{BLUE}╔══════════════════════════════════════════════════════════════╗{RESET}")
    print(f"{BOLD}{BLUE}║          AgentBoard — Multi-Agent MCP Live Demo             ║{RESET}")
    print(f"{BOLD}{BLUE}╚══════════════════════════════════════════════════════════════╝{RESET}")

    with tempfile.TemporaryDirectory(prefix="agentboard-demo-") as tmp_dir:
        tmp_board = prepare_temp_board(source_board, Path(tmp_dir) / "board")
        preferred_port = args.port if args.port is not None else (8765 if args.dashboard else None)
        port = free_port(preferred=preferred_port)
        dashboard_url = f"http://127.0.0.1:{port}/"
        mcp_url = f"http://127.0.0.1:{port}/mcp"

        proc = start_demo_server(tmp_board, port=port, timeout=args.startup_timeout)
        try:
            if args.dashboard:
                print(
                    f"\n  {BOLD}{CYAN}Dashboard URL:{RESET} {BOLD}{dashboard_url}{RESET}"
                    f"  {DIM}(MCP: {mcp_url}){RESET}\n",
                    flush=True,
                )
            asyncio.run(run_demo_scenario(mcp_url, step_delay=step_delay, dashboard=args.dashboard))
            elapsed = time.monotonic() - started
            print(f"\n{GREEN}{BOLD}✓ Demo completed cleanly in {elapsed:.2f}s{RESET}", flush=True)

            if args.dashboard:
                print(
                    f"\n{CYAN}{BOLD}Dashboard is live at {dashboard_url}{RESET} "
                    f"{DIM}— press Ctrl-C to stop the server.{RESET}\n",
                    flush=True,
                )
                stop_requested = False

                def _handle_term(_signum: int, _frame: Any) -> None:
                    nonlocal stop_requested
                    stop_requested = True

                prev_sigterm = signal.signal(signal.SIGTERM, _handle_term)
                try:
                    while not stop_requested and proc.poll() is None:
                        time.sleep(0.25)
                except KeyboardInterrupt:
                    print(f"\n{DIM}Shutting down AgentBoard demo server...{RESET}", flush=True)
                finally:
                    signal.signal(signal.SIGTERM, prev_sigterm)
        finally:
            stop_demo_server(proc)

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
