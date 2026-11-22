"""Command-line interface for AgentBoard."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agentboard.hooks import (
    _extract_tool_json,
    _server_owns_store,
    install_post_commit_hook,
    read_server_url,
    run_post_commit,
)
from agentboard.server import DEFAULT_HOST, DEFAULT_MCP_PATH, DEFAULT_PORT, serve
from agentboard.store import Board, DEFAULT_STORE_PATH

DEMO_CLAIM_TTL_MINUTES = 30 * 24 * 60  # 30 days so committed demo claims stay fresh


def seed_demo_board(board: Board) -> dict[str, Any]:
    """Populate a realistic multi-agent todo web app demo board."""
    for agent in ("claude", "codex", "gemini"):
        board.register_agent(agent)

    board.plan_tasks(
        [
            {
                "id": "T-1",
                "title": "Scaffold FastAPI backend and project layout",
                "status": "done",
                "assigned_to": "claude",
                "touches": ["backend/main.py", "backend/db.py"],
            },
            {
                "id": "T-2",
                "title": "Define Todo ORM model and Alembic migration",
                "status": "done",
                "assigned_to": "claude",
                "depends_on": ["T-1"],
                "touches": ["backend/models.py", "backend/db.py"],
            },
            {
                "id": "T-3",
                "title": "Implement CRUD /api/todos endpoints",
                "status": "in_progress",
                "assigned_to": "claude",
                "depends_on": ["T-2"],
                "touches": ["backend/api/todos.py", "backend/schemas.py"],
            },
            {
                "id": "T-4",
                "title": "Build React todo list and optimistic toggle UI",
                "status": "in_progress",
                "assigned_to": "codex",
                "depends_on": ["T-3"],
                "touches": ["frontend/src/App.tsx", "frontend/src/api.ts"],
            },
            {
                "id": "T-5",
                "title": "Add cookie-based JWT auth middleware",
                "status": "todo",
                "depends_on": ["T-1"],
                "touches": ["backend/auth.py"],
            },
            {
                "id": "T-6",
                "title": "Protect todo routes with auth dependency",
                "status": "blocked",
                "assigned_to": "gemini",
                "depends_on": ["T-3", "T-5"],
                "touches": ["backend/api/todos.py", "backend/auth.py"],
            },
            {
                "id": "T-7",
                "title": "Write API integration tests for todo lifecycle",
                "status": "in_progress",
                "assigned_to": "gemini",
                "depends_on": ["T-2"],
                "touches": ["tests/test_todos_api.py"],
            },
            {
                "id": "T-8",
                "title": "Add keyboard shortcuts and filter bar to frontend",
                "status": "todo",
                "depends_on": ["T-1"],
                "touches": ["frontend/src/Filters.tsx"],
            },
        ]
    )

    # Active claims for in-progress work (long TTL so committed demo never looks expired)
    board.claim_files(
        "claude",
        ["backend/api/todos.py", "backend/schemas.py"],
        task_id="T-3",
        ttl_minutes=DEMO_CLAIM_TTL_MINUTES,
    )
    board.claim_files(
        "codex",
        ["frontend/src/App.tsx", "frontend/src/api.ts"],
        task_id="T-4",
        ttl_minutes=DEMO_CLAIM_TTL_MINUTES,
    )
    board.claim_files(
        "gemini",
        ["tests/test_todos_api.py"],
        task_id="T-7",
        ttl_minutes=DEMO_CLAIM_TTL_MINUTES,
    )

    # 4 decisions, including one superseded decision (skip if already seeded)
    existing_decisions = {d["id"] for d in board.board_snapshot()["decisions"]}
    if "D-1" not in existing_decisions:
        board.log_decision(
            agent="claude",
            summary="Use raw sqlite3 queries for todo persistence",
            rationale="Fastest initial prototype with zero ORM overhead.",
            about_paths=["backend/db.py", "backend/models.py"],
            about_task="T-1",
            decision_id="D-1",
        )
    if "D-2" not in existing_decisions:
        board.log_decision(
            agent="codex",
            summary="Use optimistic UI updates for toggling todo completion",
            rationale="Checkbox toggles feel instant and roll back cleanly on API error.",
            about_paths=["frontend/src/App.tsx", "frontend/src/api.ts"],
            about_task="T-4",
            decision_id="D-2",
        )
    if "D-3" not in existing_decisions:
        board.log_decision(
            agent="claude",
            summary="Switch persistence layer to SQLAlchemy 2.0 + Alembic migrations",
            rationale="Schema changes for auth and due dates need repeatable migrations and typed models.",
            about_paths=["backend/db.py", "backend/models.py"],
            about_task="T-2",
            supersedes="D-1",
            decision_id="D-3",
        )
    if "D-4" not in existing_decisions:
        board.log_decision(
            agent="gemini",
            summary="Store JWT access tokens in httpOnly SameSite=Lax cookies",
            rationale="Avoids exposing tokens to XSS in localStorage while keeping SPA requests simple.",
            about_paths=["backend/auth.py"],
            about_task="T-5",
            decision_id="D-4",
        )

    # 3 commits from completed and ongoing work
    board.record_commit(
        sha="a1b2c3d",
        message="feat: scaffold FastAPI app and database config",
        files=["backend/main.py", "backend/db.py"],
        task_id="T-1",
    )
    board.record_commit(
        sha="e4f5a6b",
        message="feat: add SQLAlchemy Todo model and initial migration",
        files=["backend/models.py", "backend/db.py"],
        task_id="T-2",
    )
    board.record_commit(
        sha="c7d8e9f",
        message="wip: add GET/POST /api/todos endpoints and Pydantic schemas",
        files=["backend/api/todos.py", "backend/schemas.py"],
        task_id="T-3",
    )

    return board.board_snapshot()


def format_status(snapshot: dict[str, Any]) -> str:
    """Format a board snapshot into a readable terminal summary."""
    lines: list[str] = []
    lines.append(f"AgentBoard Status (as of {snapshot['generated_at']})")
    lines.append("=" * 64)

    agents = snapshot["agents"]
    lines.append(f"\nAgents ({len(agents)}):")
    if not agents:
        lines.append("  (none)")
    for a in agents:
        tasks_str = ", ".join(a["open_tasks"]) if a["open_tasks"] else "none"
        claims_str = ", ".join(a["active_claims"]) if a["active_claims"] else "none"
        lines.append(f"  - {a['name']}: open_tasks=[{tasks_str}] claims=[{claims_str}]")

    tasks = snapshot["tasks"]
    lines.append(f"\nTasks ({len(tasks)}):")
    if not tasks:
        lines.append("  (none)")
    for t in tasks:
        owner = t["assigned_to"] or "unassigned"
        deps = f" deps={t['depends_on']}" if t["depends_on"] else ""
        lines.append(f"  - [{t['status']:<11}] {t['id']} ({owner}): {t['title']}{deps}")

    claims = snapshot["claims"]
    lines.append(f"\nActive Claims ({len(claims)}):")
    if not claims:
        lines.append("  (none)")
    for c in claims:
        task_ref = f" task={c['task_id']}" if c.get("task_id") else ""
        lines.append(f"  - {c['path']} <- {c['agent']}{task_ref} (expires {c['expires_at']})")

    decisions = snapshot["decisions"]
    lines.append(f"\nDecisions ({len(decisions)}):")
    if not decisions:
        lines.append("  (none)")
    for d in decisions:
        state = "ACTIVE" if d["active"] else f"SUPERSEDED by {','.join(d['superseded_by'])}"
        lines.append(f"  - {d['id']} [{state}] ({d['agent']}): {d['summary']}")

    commits = snapshot["commits"]
    lines.append(f"\nCommits ({len(commits)}):")
    if not commits:
        lines.append("  (none)")
    for cm in commits:
        task_ref = f" [{cm['task_id']}]" if cm.get("task_id") else ""
        lines.append(f"  - {cm['sha']}{task_ref}: {cm['message']} ({', '.join(cm['files'])})")

    handoffs = snapshot["handoffs"]
    if handoffs:
        lines.append(f"\nHandoffs ({len(handoffs)}):")
        for h in handoffs:
            lines.append(f"  - {h['from_agent']} -> {h['to_agent']} at {h['at']}: {h['note']}")

    return "\n".join(lines)


def _cmd_init(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    with Board.open(store_path) as board:
        board.flush()
    print(f"Initialized AgentBoard store at {store_path}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    print(
        f"AgentBoard server listening on:\n"
        f"  Dashboard: http://{args.host}:{args.port}/\n"
        f"  MCP HTTP:  http://{args.host}:{args.port}{args.path}\n"
        f"  Store:     Relate directory store: {store_path}",
        flush=True,
    )
    serve(store_path, host=args.host, port=args.port, path=args.path)
    return 0


def _server_is_reachable(host: str, port: int, timeout: float = 0.5) -> bool:
    url = f"http://{host}:{port}/api/snapshot"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return int(getattr(resp, "status", 0)) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _cmd_dashboard(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    url = f"http://{args.host}:{args.port}/"

    if not args.read_only and _server_is_reachable(args.host, args.port):
        print(f"AgentBoard dashboard is already live at {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        return 0

    if args.read_only and not store_path.exists():
        print(
            f"Error: AgentBoard store not found at {store_path}. Run `agentboard init` first.",
            file=sys.stderr,
        )
        return 1

    mode_note = " (read-only)" if args.read_only else f" (MCP: http://{args.host}:{args.port}{args.path})"
    print(
        f"Starting AgentBoard dashboard at {url}{mode_note}\n"
        f"  Store: Relate directory store: {store_path}",
        flush=True,
    )
    if args.open:
        def _open_when_ready() -> None:
            for _ in range(40):
                if _server_is_reachable(args.host, args.port, timeout=0.25):
                    webbrowser.open(url)
                    return
                time.sleep(0.1)

        threading.Thread(target=_open_when_ready, daemon=True).start()

    serve(
        store_path,
        host=args.host,
        port=args.port,
        path=args.path,
        read_only=bool(args.read_only),
    )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    if not store_path.exists():
        print(
            f"Error: AgentBoard store not found at {store_path}. Run `agentboard init` first.",
            file=sys.stderr,
        )
        return 1
    with Board.open(store_path, read_only=True) as board:
        snapshot = board.board_snapshot()
    if args.json:
        print(json.dumps(snapshot, indent=2))
    else:
        print(format_status(snapshot))
    return 0


async def _take_next_via_mcp(url: str, agent: str) -> dict[str, Any]:
    async with httpx2.AsyncClient(trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                response = await session.call_tool("take_next", {"agent": agent})
                if response.model_dump(by_alias=True).get("isError"):
                    raise RuntimeError(f"take_next failed: {response.content}")
                return _extract_tool_json(response)


def _cmd_next(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    url = read_server_url(store_path)
    if url and _server_owns_store(url, store_path):
        result = asyncio.run(_take_next_via_mcp(url, args.agent))
    else:
        with Board.open(store_path) as board:
            result = board.take_next(args.agent)
    print(json.dumps(result, indent=2))
    return 0


def _cmd_seed_demo(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    if args.reset and store_path.exists():
        shutil.rmtree(store_path)
    with Board.open(store_path) as board:
        snapshot = seed_demo_board(board)
        board.flush()
    print(
        f"Seeded demo AgentBoard at {store_path}: "
        f"{len(snapshot['agents'])} agents, "
        f"{len(snapshot['tasks'])} tasks, "
        f"{len(snapshot['claims'])} claims, "
        f"{len(snapshot['decisions'])} decisions, "
        f"{len(snapshot['commits'])} commits."
    )
    return 0


def _cmd_hook_install(args: argparse.Namespace) -> int:
    repo = Path(args.repo) if args.repo else None
    result = install_post_commit_hook(repo_path=repo, db_path=args.db)
    status = "Updated" if result["already_installed"] else "Installed"
    chain_note = (
        f" (chained existing hook at {result['chained_path']})"
        if result["chained"]
        else ""
    )
    print(f"{status} AgentBoard post-commit hook at {result['hook_path']}{chain_note}")
    return 0


def _cmd_hook_post_commit(args: argparse.Namespace) -> int:
    repo = Path(args.repo) if args.repo else None
    result = run_post_commit(
        repo_path=repo,
        store_path=args.db,
        server_url=args.url,
    )
    task_str = f" task={result['task_id']}" if result.get("task_id") else ""
    print(
        f"Recorded commit {result['sha'][:8]}{task_str} "
        f"({len(result.get('files', []))} files) via {result['via']}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentboard",
        description="AgentBoard: shared coordination graph for parallel coding agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize the .agentboard/board directory store.")
    p_init.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_init.set_defaults(func=_cmd_init)

    p_serve = sub.add_parser("serve", help="Run the MCP streamable HTTP + dashboard server.")
    p_serve.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_serve.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default 127.0.0.1).")
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default 8765).")
    p_serve.add_argument("--path", default=DEFAULT_MCP_PATH, help="HTTP path (default /mcp).")
    p_serve.set_defaults(func=_cmd_serve)

    p_dash = sub.add_parser(
        "dashboard",
        help="Serve the live browser dashboard at http://127.0.0.1:8765/ alongside /mcp.",
    )
    p_dash.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_dash.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default 127.0.0.1).")
    p_dash.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default 8765).")
    p_dash.add_argument("--path", default=DEFAULT_MCP_PATH, help="MCP HTTP path (default /mcp).")
    p_dash.add_argument(
        "--read-only",
        action="store_true",
        help="Open store read-only (safe to run on another port beside an active writer).",
    )
    p_dash.add_argument(
        "--open",
        action="store_true",
        help="Open the dashboard URL in the default web browser.",
    )
    p_dash.set_defaults(func=_cmd_dashboard)

    p_status = sub.add_parser("status", help="Print the current coordination board (read-only).")
    p_status.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_status.add_argument("--json", action="store_true", help="Output raw JSON snapshot.")
    p_status.set_defaults(func=_cmd_status)

    p_next = sub.add_parser("next", help="Take the highest-ranked ready task and claim its files.")
    p_next.add_argument("--agent", required=True, help="Agent taking the task.")
    p_next.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_next.set_defaults(func=_cmd_next)

    p_seed = sub.add_parser("seed-demo", help="Populate the board with a realistic 3-agent demo.")
    p_seed.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_seed.add_argument(
        "--reset",
        action="store_true",
        help="Remove existing store directory before seeding.",
    )
    p_seed.set_defaults(func=_cmd_seed_demo)

    p_hook = sub.add_parser("hook", help="Manage and run git hooks for AgentBoard.")
    hook_sub = p_hook.add_subparsers(dest="hook_command", required=True)

    p_hook_install = hook_sub.add_parser(
        "install",
        help="Install idempotent .git/hooks/post-commit (chaining any existing hook).",
    )
    p_hook_install.add_argument("--repo", default=None, help="Path inside git repo (default cwd).")
    p_hook_install.add_argument(
        "--db",
        default=None,
        help="Optional explicit store path to bake into the hook.",
    )
    p_hook_install.set_defaults(func=_cmd_hook_install)

    p_hook_pc = hook_sub.add_parser(
        "post-commit",
        help="Record HEAD commit to AgentBoard (via MCP server if reachable, else direct).",
    )
    p_hook_pc.add_argument("--repo", default=None, help="Path inside git repo (default cwd).")
    p_hook_pc.add_argument("--db", default=None, help="Path to directory store for direct fallback.")
    p_hook_pc.add_argument(
        "--url",
        default=None,
        help="AgentBoard MCP server URL (default $AGENTBOARD_URL or http://127.0.0.1:8765).",
    )
    p_hook_pc.set_defaults(func=_cmd_hook_post_commit)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
