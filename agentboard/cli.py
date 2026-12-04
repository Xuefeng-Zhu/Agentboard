"""Command-line interface for AgentBoard."""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx2
import relate
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agentboard.codegraph import CONFIDENCE
from agentboard.hooks import (
    _extract_tool_json,
    _is_store_locked,
    _server_owns_store,
    import_git_history,
    install_post_commit_hook,
    read_server_url,
    resolve_git_root,
    run_post_commit,
    server_store,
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
        state = "stale" if a["stale"] else "live"
        if a["last_seen"] is None:
            state = "unknown"
        lines.append(f"  - {a['name']} ({state}) last_seen={a['last_seen'] or 'unknown'} "
                     f"open_tasks=[{tasks_str}] claims=[{claims_str}]")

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


def _nonnegative(raw: str) -> int:
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return value


def _cmd_quickstart(args: argparse.Namespace) -> int:
    busy = "Another writer owns this store. Stop it and rerun quickstart, or call the co_changes MCP tool to inspect existing history."
    try:
        repo = resolve_git_root(args.repo)
        store = args.db.resolve() if args.db is not None else repo / DEFAULT_STORE_PATH
        url = read_server_url(store)
        if url and _server_owns_store(url, store):
            raise ValueError(f"{busy} Server: {url}")
        with Board.open(store) as board:
            board.ingest_pending_commits(store)
            counts = import_git_history(board, repo, args.limit, args.max_files)
            pairs = board.co_changes(limit=8)
        hook = install_post_commit_hook(repo, db_path=store if args.db else None, skip_installed=True)
    except (OSError, ValueError, subprocess.CalledProcessError, relate.Error) as exc:
        message = str(exc)
        if isinstance(exc, relate.Error) and _is_store_locked(exc):
            message = busy
        elif isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            message = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
        if args.json:
            print(json.dumps({"error": message.strip()}))
        else:
            print(f"Quickstart: {message.strip()}", file=sys.stderr)
        return 1

    serve_command = "agentboard serve"
    if store != DEFAULT_STORE_PATH.resolve():
        serve_command += " --db " + shlex.quote(str(store))
    if args.db and store.parent != repo / ".agentboard":
        serve_command += " --repo " + shlex.quote(str(repo))
    url = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}{DEFAULT_MCP_PATH}"
    codex = f'[mcp_servers.agentboard]\nurl = "{url}"'
    generic = {"mcpServers": {"agentboard": {"url": url}}}
    claude = {"mcpServers": {"agentboard": {"type": "http", "url": url}}}
    instructions = "Before editing, call take_next / claim_files; declare interfaces you provide or consume."
    if args.json:
        print(json.dumps({
            **counts, "store": str(store), "hook": hook, "co_changes": pairs,
            "serve": serve_command, "codex_toml": codex, "claude_code": claude,
            "mcp_config": generic, "instructions": instructions,
        }, indent=2))
        return 0

    print("Imported {imported} commits, {files} files ({skipped_bulk} skipped as bulk).".format(**counts))
    print("\nFiles that change together")
    table = [("File", "Partner", "Shared", "Ratio (of File)", "Example SHAs")]
    for p in pairs:
        table.append((
            json.dumps(p["path"], ensure_ascii=False)[1:-1],
            json.dumps(p["partner"], ensure_ascii=False)[1:-1],
            str(p["shared"]), f"{p['shared']}/{p['total']} ({p['ratio']:.0%})", ", ".join(p["examples"]),
        ))
    widths = [max(map(len, column)) for column in zip(*table)]
    for row in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    if not pairs:
        print("No pair shares at least two recorded commits.")
    print(f"\nStart the server\n{serve_command}")
    print(f"\nCodex (~/.codex/config.toml)\n{codex}")
    print("\nClaude Code (.mcp.json)\n" + json.dumps(claude, separators=(",", ":")))
    print("\nGeneric MCP JSON\n" + json.dumps(generic, separators=(",", ":")))
    print(f"\n{instructions}")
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
    serve(store_path, host=args.host, port=args.port, path=args.path, lease_seconds=args.lease_seconds,
          tool_profile=args.tool_profile, repo=resolve_git_root(args.repo) if args.repo else None)
    return 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    url = f"http://{args.host}:{args.port}/"

    live_store = server_store(url, timeout=0.5) if not args.read_only else {}
    if live_store:
        if live_store.get("abs_path") != str(store_path.resolve()):
            raise ValueError(f"{url} serves a different store. Choose another port for {store_path}.")
        print(f"AgentBoard dashboard is already live at {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        return 0

    if args.read_only and not store_path.exists():
        raise ValueError(f"AgentBoard store not found at {store_path}. Run `agentboard init` first.")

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
        raise ValueError(f"AgentBoard store not found at {store_path}. Run `agentboard init` first.")
    with Board.open(store_path, read_only=True) as board:
        snapshot = board.board_snapshot()
    if args.json:
        print(json.dumps(snapshot, indent=2))
    else:
        print(format_status(snapshot))
    return 0


def _print_decision_routes(decisions):
    for decision in decisions:
        status = "" if decision["active"] else " (superseded by " + ", ".join(decision["superseded_by"]) + ")"
        unit = "hop" if decision["hops"] == 1 else "hops"
        print(f"{decision['id']}{status} on {decision['about']} "
              f"({decision['direction']}, {decision['hops']} {unit})  {decision['summary']}")
        print(f"  {decision['rationale']}")
        for edge in decision["route"]:
            print(f"  {edge['source']} —{edge['type']} "
                  f"[{edge['confidence'] or 'unknown'} · {edge['via'] or 'unrecorded'}]→ {edge['target']}")


def _cmd_why(args: argparse.Namespace) -> int:
    with Board.open(args.db, read_only=True) as board:
        result = board.why(args.path, args.depth)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if result["decisions"]:
        for decision in reversed(result["decisions"]):
            status = "active" if decision["active"] else "superseded by " + ", ".join(decision["superseded_by"])
            print(f"{decision['id']} ({decision['agent']}, {status})  {decision['summary']}")
            print(f"  {decision['rationale']}")
    else:
        print(f"No decisions recorded about {args.path}.")
    if args.depth:
        _print_decision_routes(result["related_decisions"])
        _print_decision_routes(result["superseded_related_decisions"])
    return 0


def _cmd_recall(args: argparse.Namespace) -> int:
    with Board.open(args.db, read_only=True) as board:
        result = board.recall_decisions(args.query, args.k, ranker=args.ranker)
    if args.json:
        print(json.dumps(result, indent=2))
    elif result["results"]:
        for item in result["results"]:
            print(f"{item['score']:.4f}  {item['id']}  {item['summary']}")
    else:
        print("No decisions found.")
    return 0


async def _call_via_mcp(url: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async with httpx2.AsyncClient(trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                response = await session.call_tool(tool, arguments)
                if response.model_dump(by_alias=True).get("isError"):
                    raise RuntimeError(f"{tool} failed: {response.content}")
                return _extract_tool_json(response)


def _cmd_next(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    url = read_server_url(store_path)
    if url and _server_owns_store(url, store_path):
        result = asyncio.run(_call_via_mcp(url, "take_next", {"agent": args.agent}))
    else:
        with Board.open(store_path) as board:
            result = board.take_next(args.agent)
    print(json.dumps(result, indent=2))
    return 0


def _cmd_index(args: argparse.Namespace) -> int:
    try:
        root = resolve_git_root(args.repo)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Could not open Git repository at {args.repo}.") from exc
    store = args.db or root / DEFAULT_STORE_PATH
    url = read_server_url(store)
    live_store = server_store(url) if url else {}
    if url and live_store.get("abs_path") == str(store.resolve()) and not live_store.get("read_only"):
        if live_store.get("repo") != str(root):
            raise ValueError(f"The writer at {url} must serve {root} to index that repository. "
                             "Restart it from the requested repository or use a separate store.")
        result = asyncio.run(_call_via_mcp(url, "index_code", {}))
    else:
        with Board.open(store) as board:
            result = board.index_code(repo=root)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Indexed {len(result['indexed'])} changed files, removed {len(result['removed'])}, "
              f"skipped {len(result['skipped'])}.")
    return 0


def _cmd_impact(args: argparse.Namespace) -> int:
    if not args.db.exists():
        raise ValueError(f"No board at {args.db}. Run agentboard index first.")
    with Board.open(args.db, read_only=True) as board:
        result = board.impact(args.target, args.agent, args.min_confidence)
    if args.json:
        print(json.dumps(result, indent=2))
    elif result["status"] != "ok":
        print(f"{args.target} — {result['status'].replace('_', ' ')}")
        for candidate in result["candidates"]:
            print(f"  {candidate}")
    else:
        print(f"Impact of {args.target}")
        for hit in result["dependents"]:
            unit = "hop" if hit["depth"] == 1 else "hops"
            print(f"  {hit['depth']} {unit:4}  {hit['kind']:6}  {hit['id']}  [{hit['confidence']}]")
        print(f"Dependents {len(result['dependents'])} · Claims {len(result['claims'])} · "
              f"In progress {len(result['tasks'])} · Decision links {len(result['decisions'])}")
        for key, label in (("claims", "Claim"), ("tasks", "Task")):
            for row in result[key]:
                print(f"  {label}  {row['path']} — {row['agent']} ({row['task_id'] or 'no task'})")
        for row in result["decisions"]:
            print(f"  {row['id']} on {row['about']} — {row['summary']}")
        _print_decision_routes(result["decisions_on_dependents"])
    return 0 if result["status"] == "ok" else 1


def _cmd_path(args: argparse.Namespace) -> int:
    if not args.db.exists():
        raise ValueError(f"No board at {args.db}. Run agentboard index first.")
    with Board.open(args.db, read_only=True) as board:
        result = board.code_path(args.source, args.target, args.max_hops)
    if args.json:
        print(json.dumps(result, indent=2))
    elif result["status"] == "no_path":
        print(f"No directed path from {args.source} to {args.target} within {args.max_hops} hops.")
    elif result["status"] != "ok":
        print(f"{result[result['endpoint']]} — {result['status'].replace('_', ' ')}")
        for candidate in result["candidates"]:
            print(f"  {candidate}")
    else:
        for route in result["paths"]:
            print(route["nodes"][0]["id"])
            for hop in route["hops"]:
                print(f"  —{hop['type']} [{hop['confidence']} · {hop['via']}]→ {hop['target']}")
        for claim in result["claims"]:
            print(f"  Claim  {claim['path']} — {claim['agent']} ({claim['task_id'] or 'no task'})")
    return 0 if result["status"] == "ok" else 1


def _cmd_seed_demo(args: argparse.Namespace) -> int:
    store_path = Path(args.db)
    if args.reset and store_path.exists():
        try:
            repo_root = resolve_git_root(store_path)
        except (OSError, subprocess.CalledProcessError):
            repo_root = None
        try:
            manifest = json.loads((store_path / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        if (store_path.is_symlink() or store_path.resolve() == repo_root
                or (store_path / ".git").exists() or not isinstance(manifest, dict)
                or not manifest.get("codec") or "checkpoint_lsn" not in manifest
                or not (store_path / ".relate/schema/schema.cypher").is_file()
                or not (store_path / "wal").is_dir()):
            print(f"Refusing to reset {store_path}: expected a Relate store outside the repository root.",
                  file=sys.stderr)
            return 1
    with Board.open(store_path) as board:
        if args.reset:
            board.clear()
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
    action = "Queued" if result["via"] == "queued" else "Synced"
    print(
        f"{action} history through {result['sha'][:8]}{task_str} "
        f"({len(result.get('files', []))} files) via {result['via']}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentboard",
        description="AgentBoard: shared coordination graph for parallel coding agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    from agentboard.eval.coord import run as run_coord_eval
    from agentboard.eval.memory import run as run_memory_eval

    evaluation = sub.add_parser("eval", help="Replay historical workloads.")
    suites = evaluation.add_subparsers(dest="suite", required=True)
    coord = suites.add_parser("coord", help="Replay pinned coordination windows across three repositories.")
    coord.add_argument("--split", choices=("older", "newer"), default="newer")
    coord.add_argument("--fast", action="store_true", help="First two windows and seeds per repository.")
    coord.add_argument("--output", type=Path, help="Output root (default docs/eval/coord).")
    coord.set_defaults(func=run_coord_eval)

    memory = suites.add_parser("memory", help="Replay decision and file retrieval in a fresh Relate store.")
    memory.add_argument("--split", choices=("older", "newer"), default="newer")
    memory.add_argument("--fast", action="store_true", help="Score the first five Flask cases in the split.")
    memory.add_argument("--output", type=Path, help="Directory for raw rankings and summary JSON.")
    memory.set_defaults(func=run_memory_eval)

    quick = sub.add_parser("quickstart", help="Import Git history and discover files that change together.")
    quick.add_argument("repo", nargs="?", type=Path, default=Path("."), help="Git repository (default cwd).")
    quick.add_argument("--db", type=Path, help="Store path (default REPO/.agentboard/board).")
    quick.add_argument("--limit", type=_nonnegative, default=100, help="Non-merge commits to inspect (default 100).")
    quick.add_argument("--max-files", type=_nonnegative, default=30, help="Skip larger commits (default 30 files).")
    quick.add_argument("--json", action="store_true", help="Print the report and client settings as JSON.")
    quick.set_defaults(func=_cmd_quickstart)

    index = sub.add_parser("index", help="Index tracked Python, JavaScript and TypeScript code.")
    index.add_argument("--repo", type=Path, default=Path("."))
    index.add_argument("--db", type=Path, help="Store path (default REPO/.agentboard/board).")
    index.add_argument("--json", action="store_true")
    index.set_defaults(func=_cmd_index)

    impact = sub.add_parser("impact", help="Inspect dependent code, active work and decisions.")
    impact.add_argument("target", help="Repository path, unique symbol name, or path::qualified.name.")
    impact.add_argument("--db", type=Path, default=DEFAULT_STORE_PATH)
    impact.add_argument("--agent", help="Exclude this agent's claims and assignments.")
    impact.add_argument("--min-confidence", choices=CONFIDENCE, default="INFERRED")
    impact.add_argument("--json", action="store_true")
    impact.set_defaults(func=_cmd_impact)

    path = sub.add_parser("path", help="Find shortest directed dependency paths between files or symbols.")
    path.add_argument("source")
    path.add_argument("target")
    path.add_argument("--max-hops", type=_nonnegative, default=6)
    path.add_argument("--db", type=Path, default=DEFAULT_STORE_PATH)
    path.add_argument("--json", action="store_true")
    path.set_defaults(func=_cmd_path)

    p_init = sub.add_parser("init", help="Initialize the .agentboard/board directory store.")
    p_init.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_init.set_defaults(func=_cmd_init)

    p_serve = sub.add_parser("serve", help="Run the MCP streamable HTTP + dashboard server.")
    p_serve.add_argument("--repo", type=Path, help="Git repository to index for a custom store.")
    p_serve.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_serve.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default 127.0.0.1).")
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default 8765).")
    p_serve.add_argument("--path", default=DEFAULT_MCP_PATH, help="HTTP path (default /mcp).")
    p_serve.add_argument("--lease-seconds", type=int, help="Agent lease duration (default $AGENTBOARD_LEASE_SECONDS or 600).")
    p_serve.add_argument("--tool-profile", choices=("full", "read"),
                         help="MCP tools to register (default $AGENTBOARD_TOOL_PROFILE or full).")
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

    recall = sub.add_parser("recall", help="Rank prior decisions using the code graph.")
    recall.add_argument("query")
    recall.add_argument("-k", type=int, default=5, help="Number of results.")
    recall.add_argument("--ranker", choices=("graph", "no_impact", "vector"), default="graph")
    recall.add_argument("--db", type=Path, default=DEFAULT_STORE_PATH)
    recall.add_argument("--json", action="store_true", help="Include rationale and graph context.")
    recall.set_defaults(func=_cmd_recall)

    why = sub.add_parser("why", help="Read decisions about a file, most recent first.")
    why.add_argument("path", help="Repository-relative file path.")
    why.add_argument("--depth", type=int, choices=range(4), default=0,
                     help="Follow imports and calls up to this many hops in either direction.")
    why.add_argument("--db", type=Path, default=DEFAULT_STORE_PATH)
    why.add_argument("--json", action="store_true", help="Include commits, tasks, claims and related decisions.")
    why.set_defaults(func=_cmd_why)

    p_next = sub.add_parser("next", help="Take the highest-ranked ready task and claim its files.")
    p_next.add_argument("--agent", required=True, help="Agent taking the task.")
    p_next.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_next.set_defaults(func=_cmd_next)

    p_seed = sub.add_parser("seed-demo", help="Populate the board with a realistic 3-agent demo.")
    p_seed.add_argument("--db", default=str(DEFAULT_STORE_PATH), help="Path to directory store.")
    p_seed.add_argument(
        "--reset",
        action="store_true",
        help="Clear existing graph data before seeding.",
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
        help="Record HEAD and missing first-parent commits (up to 20, via MCP, direct store, or queue).",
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
    try:
        return int(args.func(args))
    except (ValueError, OSError, relate.Error, subprocess.CalledProcessError) as exc:
        message = str(exc)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            message = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
        if getattr(args, "json", False):
            print(json.dumps({"error": message.strip()}))
        else:
            print(f"agentboard: {message.strip()}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
