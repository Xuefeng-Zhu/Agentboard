"""MCP streamable-HTTP server and live browser dashboard for AgentBoard."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from agentboard import navigation
from agentboard.db_thread import DBWorker
from agentboard.store import DEFAULT_STORE_PATH, fmt_ts, utc_now

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MCP_PATH = "/mcp"
WEB_DIR = Path(__file__).with_name("web")
DECISION_PATH_LIMIT = 3
DECISION_RATIONALE_LIMIT = 400
WHY_COMMIT_LIMIT = 5
WHY_RELATED_LIMIT = 5
LOCATE_GUIDANCE = "Call locate(task) first to find where to edit, then read the returned line ranges (sed -n start,endp)."


def _decision_preview(decision: dict[str, Any], rationale: str) -> dict[str, Any]:
    if len(rationale) > DECISION_RATIONALE_LIMIT:
        rationale = rationale[:DECISION_RATIONALE_LIMIT - 1] + "…"
    preview = {"id": decision["id"], "summary": decision["summary"], "rationale": rationale}
    if "about_paths" in decision:
        paths = decision["about_paths"] or []
        preview["about_paths"] = paths[:DECISION_PATH_LIMIT]
        if len(paths) > DECISION_PATH_LIMIT:
            preview["about_paths_total"] = len(paths)
    return preview


def _compact_decision(decision: dict[str, Any]) -> dict[str, Any]:
    """Preview a ranked decision: what it says, how it ranks, where it applies, and whether it still holds."""
    preview = _decision_preview(decision, decision.get("rationale") or "")
    if "score" in decision:
        preview["score"] = decision["score"]
    if "label" in decision:
        preview["label"] = decision["label"]
    for field in ("about_tasks", "supersedes", "superseded_by"):
        if decision.get(field):
            preview[field] = decision[field][:DECISION_PATH_LIMIT]
    if decision.get("active") is False or decision.get("superseded"):
        preview["superseded"] = True
    if decision.get("commits"):
        preview["commits_total"] = len(decision["commits"])
    return preview


def _why_decision(decision: dict[str, Any]) -> dict[str, Any]:
    rationale = decision.get("rationale") or ""
    # Imported commit bodies often repeat the entire summary as their subject.
    if rationale.startswith(decision["summary"] + "\n"):
        rationale = rationale[len(decision["summary"]):].lstrip()
    preview = _decision_preview(decision, rationale)
    preview["active"] = decision["active"]
    for key in ("supersedes", "superseded_by"):
        if decision.get(key):
            preview[key] = decision[key]
    return preview


def _compact_why(result: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"path": result["path"]}
    seen = set()
    for key in ("decisions", "related", "related_decisions", "superseded_related_decisions"):
        decisions = result.get(key, [])
        if not decisions:
            continue
        selected = decisions if key == "decisions" else decisions[:WHY_RELATED_LIMIT]
        if len(selected) < len(decisions):
            out[f"{key}_total"] = len(decisions)
        previews = []
        for decision in selected:
            decision_id = decision["id"]
            preview = {"id": decision_id} if decision_id in seen else _why_decision(decision)
            seen.add(decision_id)
            if "route" in decision:
                preview.update(file=decision["file"], direction=decision["direction"], route=decision["route"])
                if decision["about"] != decision["file"]:
                    preview["about"] = decision["about"]
            previews.append(preview)
        out[key] = previews

    commits = result.get("commits") or []
    if commits:
        out["commits"] = []
        for commit in commits[-WHY_COMMIT_LIMIT:]:
            message = commit.get("message") or ""
            subject = message.splitlines()[0][:120] if message else ""
            out["commits"].append({"sha": commit["sha"][:12], "message": subject})
        if len(commits) > WHY_COMMIT_LIMIT:
            out["commits_total"] = len(commits)
    if result.get("co_changes"):
        out["co_changes"] = [
            {key: change[key] for key in ("partner", "shared", "total")} for change in result["co_changes"]
        ]
    for key in ("current_claim", "tasks", "contract_conflicts"):
        if result.get(key):
            out[key] = result[key]
    return out


def _minified(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def _anchor_previews(repo_root: Path, previews: list[dict], commits: dict[str, str], path: str | None) -> None:
    for decision in previews:
        revision = commits.get(decision["id"], decision["id"])
        paths = [path] if path else decision.get("about_paths", [])
        for candidate in paths:
            anchors = navigation.decision_anchors(repo_root, revision, candidate)
            if anchors:
                decision["anchors"] = anchors if path else {candidate: anchors[:2]}
                break


def _describe_store(store_path: str | Path, *, read_only: bool) -> dict[str, Any]:
    raw = str(store_path)
    if raw == ":memory:":
        mode = "Relate in-memory store"
        display = ":memory:"
    elif raw.endswith(".rl"):
        mode = "Relate single-file store"
        display = raw
    else:
        mode = "Relate directory store"
        p = Path(store_path)
        try:
            rel = p.resolve().relative_to(Path.cwd().resolve())
            display = rel.as_posix()
        except ValueError:
            display = p.as_posix()
    display = os.environ.get("AGENTBOARD_DISPLAY_PATH", display)
    abs_path = raw if raw == ":memory:" else str(Path(store_path).resolve())
    return {
        "mode": mode,
        "abs_path": abs_path,
        "path": display,
        "read_only": read_only,
        "label": f"{mode}: {display}",
    }


def create_server(
    store_path: str | Path = DEFAULT_STORE_PATH,
    *,
    worker: DBWorker | None = None,
    read_only: bool = False,
    lease_seconds: int | None = None,
    tool_profile: str | None = None,
    advertise_url: str | None = None,
    repo: str | Path | None = None,
) -> tuple[MCPServer, DBWorker]:
    """Build the AgentBoard MCPServer + dashboard HTTP routes and its single-thread DBWorker."""
    if tool_profile is None:
        tool_profile = os.environ.get("AGENTBOARD_TOOL_PROFILE", "full")
    if tool_profile not in ("full", "read"):
        raise ValueError(f"Unknown tool profile {tool_profile!r}. Choose 'full' or 'read'.")

    v2 = os.environ.get("AGENTBOARD_V2") != "0"
    v3 = os.environ.get("AGENTBOARD_V3") != "0"
    owns_worker = worker is None
    db_worker = worker if worker is not None else DBWorker(
        store_path, read_only=read_only, lease_seconds=lease_seconds,
    )
    effective_store_path = db_worker.store_path
    effective_read_only = db_worker.read_only
    caption_state: dict[str, Any] = {"text": "", "seq": 0, "updated_at": None}

    from agentboard.hooks import resolve_git_root

    # A conventional board belongs to its parent repo even when launched elsewhere.
    location = Path(effective_store_path).resolve().parent
    if location.name == ".agentboard":
        location = location.parent
    try:
        repo_root = resolve_git_root(Path(repo) if repo is not None else location)
    except (FileNotFoundError, subprocess.CalledProcessError):
        repo_root = None

    async def add_anchors(previews: list[dict], path: str | None = None) -> None:
        if v2 and repo_root and previews:
            commits = await db_worker.acall(navigation.documented_commits, [d["id"] for d in previews])
            await asyncio.to_thread(_anchor_previews, repo_root, previews, commits, path)

    async def _ingest_pending() -> None:
        if effective_read_only or str(effective_store_path) == ":memory:":
            return
        try:
            await db_worker.acall("ingest_pending_commits", effective_store_path)
        except Exception:  # a bad queue entry must never break the board
            pass

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        if not db_worker.is_running:
            db_worker.start()
        if repo_root and not effective_read_only and await db_worker.acall("code_index_needs_refresh"):
            await db_worker.acall("index_code", repo=repo_root)
        await _ingest_pending()
        # Publish discovery only once this process holds the store's writer lock,
        # and withdraw it on shutdown, so a failed second `serve` can't clobber it.
        if advertise_url and not effective_read_only and str(effective_store_path) != ":memory:":
            from agentboard.hooks import write_server_info

            write_server_info(effective_store_path, advertise_url)
        try:
            yield
        finally:
            if advertise_url and not effective_read_only:
                from agentboard.hooks import clear_server_info

                clear_server_info(effective_store_path)
            if owns_worker:
                db_worker.close()

    mcp = MCPServer(
        name="agentboard",
        instructions=(
            "Look up decision memory and code dependencies." if tool_profile == "read" else
            "Shared coordination graph for parallel coding agents. "
            "Register yourself, use take_next() to take ready work and claim its files, "
            "call heartbeat(agent) during long stretches of local work, "
            "declare shared interfaces with declare_interface(), "
            "log architectural decisions, check why() before refactoring, "
            "find blockers with whats_blocking_me(), and hand off work cleanly."
        ) + (" " + LOCATE_GUIDANCE if v3 else ""),
        lifespan=lifespan,
    )

    # Full-profile tools are never registered on a read-profile server.
    full_tool = mcp.tool() if tool_profile == "full" else lambda fn: fn

    @full_tool
    async def register_agent(agent: str) -> dict[str, Any]:
        """Register an agent on the board (idempotent)."""
        return await db_worker.acall("register_agent", agent)

    @full_tool
    async def heartbeat(agent: str) -> dict[str, str]:
        """Renew your agent lease during long-running work."""
        return await db_worker.acall("heartbeat", agent)

    @full_tool
    async def reclaim_stale(agent: str | None = None) -> dict[str, Any]:
        """Release expired agents' work. Optionally limit reclaim to one named owner."""
        return await db_worker.acall("reclaim_stale", agent)

    @full_tool
    async def plan_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Plan one or more tasks. Each task supports: id, title, status, depends_on, touches, assigned_to."""
        return await db_worker.acall("plan_tasks", tasks)

    @full_tool
    async def take_task(agent: str, task_id: str) -> dict[str, Any]:
        """Assign an existing task to an agent and mark it in_progress."""
        return await db_worker.acall("take_task", agent, task_id)

    @full_tool
    async def take_next(agent: str) -> dict[str, Any]:
        """Resume your oldest in-progress task, including work handed off to you.
        On resume, claim available files and report conflicts in skipped. If you have
        no in-progress assignment, take the ready task with the most downstream
        dependents and claim its files. A reclaimed pickup includes reclaimed_from and idle_seconds."""
        return await db_worker.acall("take_next", agent)

    @full_tool
    async def claim_files(
        agent: str,
        paths: list[str],
        task_id: str | None = None,
        ttl_minutes: float = 30.0,
    ) -> dict[str, Any]:
        """Claim files atomically. Exact conflicts block the claim. Dependency warnings identify nearby work held by other agents."""
        return await db_worker.acall(
            "claim_files",
            agent,
            paths,
            task_id=task_id,
            ttl_minutes=ttl_minutes,
        )

    @full_tool
    async def declare_interface(
        agent: str, task_id: str, interface: str,
        provides: list[str] | None = None, requires: list[str] | None = None,
    ) -> dict[str, Any]:
        """Declare the fields your task produces or consumes for a shared API, function, or data shape.
        Each supplied list replaces that role's fields. Check conflicts and resolved_conflicts,
        and coordinate with the other agents by logging a decision or blocker before integrating."""
        return await db_worker.acall(
            "declare_interface", agent, task_id, interface, provides=provides, requires=requires,
        )

    @full_tool
    async def contract_conflicts(interface: str | None = None) -> list[dict[str, Any]]:
        """Check declared APIs, functions, and data shapes for missing providers or fields.
        Declare shared shapes with declare_interface and coordinate with the listed agents
        on a decision or blocker before integrating."""
        return await db_worker.acall("contract_conflicts", interface)

    @full_tool
    async def release(
        agent: str,
        paths: list[str] | str = "all",
    ) -> dict[str, Any]:
        """Release claimed files for an agent (pass a list of paths or 'all')."""
        return await db_worker.acall("release", agent, paths)

    @full_tool
    async def log_decision(
        agent: str,
        summary: str,
        rationale: str,
        about_paths: list[str] | None = None,
        about_task: str | None = None,
        supersedes: str | None = None,
        about_symbols: list[str] | None = None,
        about_commit: str | None = None,
    ) -> dict[str, Any]:
        """Record a decision about paths, indexed symbols, a task, or a recorded commit SHA."""
        return await db_worker.acall(
            "log_decision",
            agent,
            summary,
            rationale,
            about_paths=about_paths,
            about_task=about_task,
            supersedes=supersedes,
            about_symbols=about_symbols,
            about_commit=about_commit,
        )

    @full_tool
    async def index_code(paths: list[str] | None = None) -> dict[str, Any]:
        """Index tracked source blobs in this server's repository. Optionally limit to changed paths."""
        return await db_worker.acall("index_code", paths, repo=repo_root or Path.cwd())

    @mcp.tool()
    async def impact(path_or_symbol: str, agent: str | None = None, min_confidence: str = "INFERRED") -> dict[str, Any]:
        """Find dependents to depth three and live work. Filter edges by INFERRED, RESOLVED or EXTRACTED."""
        method = "inspect_impact" if tool_profile == "read" else "impact"
        return await db_worker.acall(method, path_or_symbol, agent, min_confidence)

    @mcp.tool()
    async def code_path(source: str, target: str, max_hops: int = 6) -> dict[str, Any]:
        """Find shortest directed dependency paths between files or symbols, with edge evidence and active claims."""
        return await db_worker.acall("code_path", source, target, max_hops)

    if v3:
        @mcp.tool(description=LOCATE_GUIDANCE, structured_output=False)
        async def locate(task: str, k: int = 3) -> str:
            return _minified(await db_worker.acall(navigation.locate, repo_root, task, k, v2))

        @mcp.tool(structured_output=False)
        async def outline(path: str) -> str:
            """List classes, functions and methods with signature lines and ranges in one repo-relative file."""
            if repo_root is None:
                raise ValueError("outline requires a repository root")
            return _minified(await db_worker.acall(navigation.outline, repo_root, path))

    @mcp.tool(structured_output=False)
    async def why(path: str, depth: int = 0) -> str:
        """Read file decisions with up to 400 rationale characters, supersession IDs, recent commits, claim and tasks.
        Set depth to 1–3 to include decisions on dependencies and dependents with their import or call routes.
        """
        result = _compact_why(await db_worker.acall("why", path, depth))
        await add_anchors(result.get("decisions", []), result["path"])
        return _minified(result)

    @mcp.tool(description="Check frequent co-change partners before editing. why() already includes the top three."
              if v3 else None)
    async def co_changes(path: str) -> list[dict[str, Any]]:
        """Call before editing a file to learn which other files usually change with it
        and may also need claiming. Returns shared commit counts and ratios."""
        if v2:
            rows = await db_worker.acall("co_changes", path, limit=3)
            return [{"partner": row["partner"], "shared": row["shared"], "ratio": round(row["ratio"], 2)}
                    for row in rows]
        return await db_worker.acall("co_changes", path)

    @mcp.tool(structured_output=False)
    async def recall_decisions(query: str, k: int = 5) -> str:
        """Rank decisions using semantic similarity, code symbols, touched files and their importers.
        Returns compact previews: up to 400 rationale characters and three paths per decision.
        Call why(path) on a listed path for file history and supersession links.
        """
        recall = await db_worker.acall("recall_decisions", query, k=k)
        results = [_compact_decision(decision) for decision in recall["results"]]
        await add_anchors(results[:3])
        return _minified({"query": recall["query"], "results": results})

    @full_tool
    async def whats_blocking_me(agent: str) -> dict[str, Any]:
        """Find dependency blockers up to five hops away and contract conflicts involving this agent."""
        return await db_worker.acall("whats_blocking_me", agent)

    @full_tool
    async def handoff(
        from_agent: str,
        to_agent: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Transfer open tasks and active file claims to another agent and return a full context bundle."""
        return await db_worker.acall("handoff", from_agent, to_agent, note=note)

    @full_tool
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

    @full_tool
    async def record_commit(
        sha: str,
        message: str,
        files: list[str],
        task_id: str | None = None,
        agent: str | None = None,
        source: Literal["agent", "hook"] = "agent",
    ) -> dict[str, Any]:
        """Record a SHA once with its changed files, optional task ID, and author (agent)."""
        await _ingest_pending()
        return await db_worker.acall(
            "record_commit",
            sha,
            message,
            files,
            task_id=task_id,
            agent=agent,
            source=source,
        )

    @full_tool
    async def board_snapshot() -> dict[str, Any]:
        """Return a complete snapshot of agents, tasks, active claims, decisions, commits, and handoffs."""
        await _ingest_pending()
        return await db_worker.acall("board_snapshot")

    @mcp.tool(structured_output=False)
    async def query(
        cypher: str,
        params: dict[str, Any] | None = None,
        limit: int = 100,
    ) -> str:
        """Execute a read-only Cypher query against the coordination graph (capped at 200 rows)."""
        return _minified(await db_worker.acall("read_query", cypher, params=params, limit=limit))

    # ---- Static browser dashboard assets ----

    @mcp.custom_route("/", methods=["GET"])
    async def dashboard_index(_request: Request) -> Response:
        return FileResponse(
            WEB_DIR / "index.html",
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @mcp.custom_route("/static/app.js", methods=["GET"])
    async def dashboard_js(_request: Request) -> Response:
        return FileResponse(
            WEB_DIR / "app.js",
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @mcp.custom_route("/static/style.css", methods=["GET"])
    async def dashboard_css(_request: Request) -> Response:
        return FileResponse(
            WEB_DIR / "style.css",
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    # ---- Read-only JSON API endpoints (all serialized onto db_worker) ----

    @mcp.custom_route("/api/snapshot", methods=["GET"])
    async def api_snapshot(_request: Request) -> Response:
        await _ingest_pending()
        snapshot = await db_worker.acall("board_snapshot")
        payload = dict(snapshot)
        payload["store"] = _describe_store(
            effective_store_path,
            read_only=effective_read_only,
        )
        payload["store"]["repo"] = str(repo_root) if repo_root else None
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/impact", methods=["GET"])
    async def api_impact(request: Request) -> Response:
        target = request.query_params.get("target", "").strip()
        if not target:
            return JSONResponse({"error": "Missing required query parameter 'target'"}, status_code=400)
        try:
            result = await db_worker.acall("inspect_impact", target, request.query_params.get("agent"),
                                           request.query_params.get("min_confidence", "INFERRED"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/path", methods=["GET"])
    async def api_path(request: Request) -> Response:
        params = request.query_params
        try:
            result = await db_worker.acall("code_path", params.get("source", "").strip(),
                                           params.get("target", "").strip(), int(params.get("max_hops", 6)))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/why", methods=["GET"])
    async def api_why(request: Request) -> Response:
        path = request.query_params.get("path", "").strip()
        if not path:
            return JSONResponse(
                {"error": "Missing required query parameter 'path'"},
                status_code=400,
            )
        try:
            result = await db_worker.acall("why", path, int(request.query_params.get("depth", 0)))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/recall", methods=["GET"])
    async def api_recall(request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        if not q:
            return JSONResponse(
                {"error": "Missing required query parameter 'q'"},
                status_code=400,
            )
        raw_k = request.query_params.get("k", "5").strip()
        try:
            k = max(1, min(int(raw_k), 50))
        except ValueError:
            return JSONResponse(
                {"error": f"Invalid integer parameter 'k': {raw_k!r}"},
                status_code=400,
            )
        result = await db_worker.acall("recall_decisions", q, k=k)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/events", methods=["GET"])
    async def api_events(request: Request) -> Response:
        since = request.query_params.get("since")
        raw_limit = request.query_params.get("limit", "100").strip()
        try:
            limit = max(1, min(int(raw_limit), 500))
        except ValueError:
            return JSONResponse(
                {"error": f"Invalid integer parameter 'limit': {raw_limit!r}"},
                status_code=400,
            )
        result = await db_worker.acall("list_events", since=since, limit=limit)
        payload = dict(result)
        payload["caption"] = caption_state["text"]
        payload["caption_seq"] = caption_state["seq"]
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/caption", methods=["GET", "POST"])
    async def api_caption(request: Request) -> Response:
        if request.method == "GET":
            return JSONResponse(dict(caption_state), headers={"Cache-Control": "no-store"})
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                {"error": "Request body must be valid JSON object with 'text'"},
                status_code=400,
            )
        if not isinstance(body, dict) or "text" not in body or not isinstance(body["text"], str):
            return JSONResponse(
                {"error": "JSON body must contain string field 'text'"},
                status_code=400,
            )
        caption_state["text"] = body["text"].strip()
        caption_state["seq"] = int(caption_state["seq"]) + 1
        caption_state["updated_at"] = fmt_ts(utc_now())
        return JSONResponse(dict(caption_state), headers={"Cache-Control": "no-store"})

    return mcp, db_worker


def serve(
    store_path: str | Path = DEFAULT_STORE_PATH,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    path: str = DEFAULT_MCP_PATH,
    read_only: bool = False,
    lease_seconds: int | None = None,
    tool_profile: str | None = None,
    repo: Path | None = None,
) -> None:
    """Start the AgentBoard MCP + Dashboard server over streamable HTTP."""
    from agentboard.hooks import format_server_url

    if repo is None and Path(store_path).parent.name != ".agentboard":
        repo = Path.cwd()
    mcp, _worker = create_server(
        store_path,
        repo=repo,
        read_only=read_only,
        lease_seconds=lease_seconds,
        tool_profile=tool_profile,
        advertise_url=format_server_url(host, port, path),
    )
    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path=path,
    )
