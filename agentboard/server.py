"""MCP streamable-HTTP server for AgentBoard."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from agentboard.db_thread import DBWorker
from agentboard.store import DEFAULT_STORE_PATH

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MCP_PATH = "/mcp"


def create_server(
    store_path: str | Path = DEFAULT_STORE_PATH,
    *,
    worker: DBWorker | None = None,
) -> tuple[MCPServer, DBWorker]:
    """Build the AgentBoard MCPServer and its backing single-thread DBWorker."""
    owns_worker = worker is None
    db_worker = worker if worker is not None else DBWorker(store_path)

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        if not db_worker.is_running:
            db_worker.start()
        try:
            yield
        finally:
            if owns_worker:
                db_worker.close()

    mcp = MCPServer(
        name="agentboard",
        instructions=(
            "Shared coordination graph for parallel coding agents. "
            "Register yourself, take tasks, claim files before editing, "
            "log architectural decisions, check why() before refactoring, "
            "find blockers with whats_blocking_me(), and hand off work cleanly."
        ),
        lifespan=lifespan,
    )

    @mcp.tool()
    async def register_agent(agent: str) -> dict[str, Any]:
        """Register an agent on the board (idempotent)."""
        return await db_worker.acall("register_agent", agent)

    @mcp.tool()
    async def plan_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Plan one or more tasks. Each task supports: id, title, status, depends_on, touches, assigned_to."""
        return await db_worker.acall("plan_tasks", tasks)

    @mcp.tool()
    async def take_task(agent: str, task_id: str) -> dict[str, Any]:
        """Assign an existing task to an agent and mark it in_progress."""
        return await db_worker.acall("take_task", agent, task_id)

    @mcp.tool()
    async def claim_files(
        agent: str,
        paths: list[str],
        task_id: str | None = None,
        ttl_minutes: float = 30.0,
    ) -> dict[str, Any]:
        """Atomically claim files for editing. On conflict, returns the holder, their task, and up to 3 unblocked unassigned alternative tasks."""
        return await db_worker.acall(
            "claim_files",
            agent,
            paths,
            task_id=task_id,
            ttl_minutes=ttl_minutes,
        )

    @mcp.tool()
    async def release(
        agent: str,
        paths: list[str] | str = "all",
    ) -> dict[str, Any]:
        """Release claimed files for an agent (pass a list of paths or 'all')."""
        return await db_worker.acall("release", agent, paths)

    @mcp.tool()
    async def log_decision(
        agent: str,
        summary: str,
        rationale: str,
        about_paths: list[str] | None = None,
        about_task: str | None = None,
        supersedes: str | None = None,
    ) -> dict[str, Any]:
        """Record an engineering decision linked to files, a task, and/or a superseded decision."""
        return await db_worker.acall(
            "log_decision",
            agent,
            summary,
            rationale,
            about_paths=about_paths,
            about_task=about_task,
            supersedes=supersedes,
        )

    @mcp.tool()
    async def why(path: str) -> dict[str, Any]:
        """Ask why a file is the way it is: returns decisions (with agent & active/superseded status), up to 3 semantically related decisions on other files, commits, active claim, and tasks."""
        return await db_worker.acall("why", path)

    @mcp.tool()
    async def recall_decisions(query: str, k: int = 5) -> dict[str, Any]:
        """Semantically search decisions by vector similarity and expand 1 hop in Cypher to include agent, files/tasks, supersession status, and commits on those files."""
        return await db_worker.acall("recall_decisions", query, k=k)

    @mcp.tool()
    async def whats_blocking_me(agent: str) -> dict[str, Any]:
        """Traverse DEPENDS_ON*1..5 from an agent's open tasks to find the deepest unassigned/not-done blockers."""
        return await db_worker.acall("whats_blocking_me", agent)

    @mcp.tool()
    async def handoff(
        from_agent: str,
        to_agent: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Transfer open tasks and active file claims to another agent and return a full context bundle."""
        return await db_worker.acall("handoff", from_agent, to_agent, note=note)

    @mcp.tool()
    async def complete_task(
        task_id: str,
        agent: str | None = None,
        release_claims: bool = True,
    ) -> dict[str, Any]:
        """Mark a task as done and optionally release file claims tied to it."""
        return await db_worker.acall(
            "complete_task",
            task_id,
            agent=agent,
            release_claims=release_claims,
        )

    @mcp.tool()
    async def record_commit(
        sha: str,
        message: str,
        files: list[str],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Record a git commit, the files it touched, and optionally the task that produced it."""
        return await db_worker.acall(
            "record_commit",
            sha,
            message,
            files,
            task_id=task_id,
        )

    @mcp.tool()
    async def board_snapshot() -> dict[str, Any]:
        """Return a complete snapshot of agents, tasks, active claims, decisions, commits, and handoffs."""
        return await db_worker.acall("board_snapshot")

    @mcp.tool()
    async def query(
        cypher: str,
        params: dict[str, Any] | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Execute a read-only Cypher query against the coordination graph (capped at 200 rows)."""
        return await db_worker.acall("read_query", cypher, params=params, limit=limit)

    return mcp, db_worker


def serve(
    store_path: str | Path = DEFAULT_STORE_PATH,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    path: str = DEFAULT_MCP_PATH,
) -> None:
    """Start the AgentBoard MCP server over streamable HTTP."""
    mcp, _worker = create_server(store_path)
    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path=path,
    )
