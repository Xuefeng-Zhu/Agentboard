"""MCP streamable-HTTP server and live browser dashboard for AgentBoard."""

from __future__ import annotations


import asyncio
import json
import math
import os
import re
import sys
import subprocess
import tokenize

from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from agentboard import codegraph
from agentboard.db_thread import DBWorker
from agentboard.store import Board, DEFAULT_STORE_PATH, _file_path, fmt_ts, utc_now

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MCP_PATH = "/mcp"
WEB_DIR = Path(codegraph.__file__).with_name("web")
RECALL_PATH_LIMIT = 3
RECALL_RATIONALE_LIMIT = 400
WHY_COMMIT_LIMIT = 5


def _compact_decision(decision: dict[str, Any]) -> dict[str, Any]:
    """Preview a ranked decision: what it says, how it ranks, where it applies, and whether it still holds."""
    rationale = decision.get("rationale") or ""
    if len(rationale) > RECALL_RATIONALE_LIMIT:
        rationale = rationale[:RECALL_RATIONALE_LIMIT - 1] + "\u2026"
    preview: dict[str, Any] = {"id": decision["id"], "summary": decision.get("summary"), "rationale": rationale}
    if "score" in decision:
        preview["score"] = decision["score"]
    if "label" in decision:
        preview["label"] = decision["label"]
    paths = decision.get("about_paths") or []
    preview["about_paths"] = paths[:RECALL_PATH_LIMIT]
    if len(paths) > RECALL_PATH_LIMIT:
        preview["about_paths_total"] = len(paths)
    for field in ("about_tasks", "supersedes", "superseded_by"):
        if decision.get(field):
            preview[field] = decision[field][:RECALL_PATH_LIMIT]
    if decision.get("active") is False or decision.get("superseded"):
        preview["superseded"] = True
    if decision.get("commits"):
        preview["commits_total"] = len(decision["commits"])
    return preview


def _compact_why(result: dict[str, Any]) -> dict[str, Any]:
    out = dict(result)
    out["related"] = [_compact_decision(d) for d in result.get("related", [])]
    commits = result.get("commits") or []
    out["commits"] = [
        {"sha": c["sha"][:12], "message": (c.get("message") or "").splitlines()[0][:120]}
        for c in commits[:WHY_COMMIT_LIMIT]
    ]
    if len(commits) > WHY_COMMIT_LIMIT:
        out["commits_total"] = len(commits)
    return {k: v for k, v in out.items() if v not in ([], None, {})} | {"path": result["path"]}


def _minified(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def _compact_co_changes(rows: list[dict]) -> list[dict]:
    return [{"partner": r["partner"], "shared": r["shared"], "ratio": round(r["ratio"], 2)} for r in rows[:3]]


V2 = os.environ.get("AGENTBOARD_V2") == "1"
LOCATE_GUIDANCE = "Call locate(task) first to find where to edit; read only the returned line ranges (sed -n start,endp)."
ANCHOR_LIMIT = 4
_anchor_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _source_file(repo_root: Path, path: str) -> Path:
    file = (repo_root / _file_path(path)).resolve()
    if not file.is_relative_to(repo_root):
        raise ValueError("Expected a file within the repository")
    return file


def _symbol_ranges(rows: list[dict], file_length: int) -> dict[str, str]:
    """Close nested declarations at the next same-or-shallower declaration."""
    ranges = {}
    following = []
    for row in reversed(rows):
        sid, start = row["id"], row["line"]
        depth = sid[len(row["path"]) + 2:].count(".")
        while following and following[-1][0] > depth:
            following.pop()
        end = following[-1][1] - 1 if following else file_length
        ranges[sid] = f"{start}-{max(start, end)}"
        following.append((depth, start))
    return ranges


def _outline(board: Board, repo_root: Path, path: str) -> dict:
    path = _file_path(path)
    rows = board._conn.execute("""
        MATCH (f:File {path:$path})-[:DEFINES]->(s:Symbol)
        RETURN s.id AS id, s.path AS path, s.kind AS kind, s.line AS line ORDER BY line, id
    """, {"path": path}).data()
    blob = _source_file(repo_root, path).read_bytes()
    lang = codegraph.LANGUAGES.get(Path(path).suffix)
    source = "graph" if rows else "parse"
    if not rows:
        if lang == "python":
            parsed = codegraph.Source(path)
            codegraph._parse_ast(parsed, blob)
        else:
            parsed = codegraph.parse(path, lang, blob) if lang else None
        if parsed:
            rows = sorted(({"id": d.id, "path": path, "line": d.line, "kind": d.kind} for d in parsed.symbols.values()),
                          key=lambda row: (row["line"], row["id"]))
    encoding = tokenize.detect_encoding(BytesIO(blob).readline)[0] if lang == "python" else "utf-8"
    lines = blob.splitlines()
    ranges = _symbol_ranges(rows, len(lines))
    symbols = []
    for row in rows:
        sid, line = row["id"], row["line"]
        symbols.append({"symbol": sid[len(path) + 2:], "kind": row["kind"], "lines": ranges[sid],
                        "signature": lines[line - 1].decode(encoding).strip()[:120] if 1 <= line <= len(lines) else ""})
    return {"path": path, "source": source, "symbols": symbols}


def _words(text: str) -> set[str]:
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return set(re.findall(r"[^\W_]+", split.casefold()))


def _lexical_scores(rows, terms, task):
    identifiers = re.findall(r"\w+(?:\.\w+)*", task)
    folded = {identifier.casefold() for identifier in identifiers}
    components = [identifier.split(".") for identifier in identifiers]
    tokens = {part for parts in components for part in parts}
    pairs = {(owner, member) for parts in components for owner, member in zip(parts, parts[1:])}
    owners = {owner for owner, _ in pairs}
    classes = {r["id"]: r["name"] for r in rows if r["kind"] == "class"}
    # A module-qualified API can also be new. An exact namespace is a useful
    # lexical hint for sibling declarations when it narrows the search to few files.
    paths = {r["path"] for r in rows}
    namespaces = {path: owners.intersection(Path(path).with_suffix("").parts) for path in paths}
    frequency = defaultdict(int)
    for names in namespaces.values():
        for name in names:
            frequency[name] += 1
    scores, reasons = {}, {}
    decision_eligible = set()
    for row in rows:
        sid, path, name = row["id"], row["path"], row["name"]
        symbol = sid[len(path) + 2:]
        parent = symbol.rpartition(".")[0]
        name_hits = terms & _words(name)
        owner_hits = terms & _words(parent)
        matched = name_hits | owner_hits | (terms & _words(path))
        if not matched:
            continue
        score = 3 * len(name_hits) + len(owner_hits) + 2 * len(matched)
        if symbol.casefold() in folded or name.casefold() in folded:
            score += 2
        if Path(path).name.casefold() in folded:
            score += 5
        owner = classes.get(f"{path}::{parent}")
        if name_hits or (owner and terms.intersection(_words(owner))):
            decision_eligible.add(sid)
        if (owner, name) in pairs:
            score += 64
            reasons[sid] = f"matched {owner}.{name}"
        elif row["kind"] == "class" and name in owners:
            score += 40
            reasons[sid] = f"owner {name}"
        elif owner in owners and name in {"__init__", "as_dict"}:
            score += 28
            reasons[sid] = f"member of {owner}"
        elif row["kind"] == "class" and name[:1].isupper() and name in tokens:
            score += 20
            reasons[sid] = f"matched {name}"
        elif not parent and not name.startswith("_") and namespaces[path]:
            namespace = min(namespaces[path], key=lambda n: (frequency[n], n))
            count = frequency[namespace]
            # Positive probabilistic IDF: ubiquitous package names carry no extra evidence.
            if count < len(paths) / 2:
                score += min(24, 5 * math.log2((len(paths) - count + 0.5) / (count + 0.5)))
                reasons[sid] = f"matched namespace {namespace}"
        scores[sid] = score
    return scores, reasons, decision_eligible


def _propagated_hops(board, seeds, files):
    for row in board._conn.execute("""
        UNWIND $seeds AS seed MATCH (s:Symbol {id:seed})-[r:CALLS]-(n:Symbol)
        WHERE s <> n RETURN seed, n.id AS id, count(CASE WHEN startNode(r) = s THEN 1 END) AS outgoing
    """, {"seeds": list(seeds)}):
        seed = row["seed"]
        direction = "CALLS from" if row["outgoing"] else "CALLS to"
        yield row["id"], min(4, 0.25 * seeds[seed]), "call", f"{direction} {seed.split('::', 1)[1]}"

    for row in board._conn.execute("""
        UNWIND $files AS path MATCH (f:File {path:path})-[r:IMPORTS]-(g:File) WHERE f <> g
        WITH path, g, count(CASE WHEN startNode(r) = f THEN 1 END) AS outgoing
        MATCH (g)-[:DEFINES]->(s:Symbol) RETURN path, g.path AS target, outgoing, collect(s.id) AS ids
    """, {"files": list(files)}):
        path, target = Path(row["path"]).name, Path(row["target"]).name
        via = f"{path} IMPORTS {target}" if row["outgoing"] else f"{target} IMPORTS {path}"
        for sid in row["ids"]:
            yield sid, min(2, 0.1 * files[row["path"]]), "import", via


def _decision_hops(board, repo_root, decisions, symbols, eligible):
    # A bare hunk header can name a method shared by several classes. Require
    # its current declaration line in that case so only the edited method wins.
    paths = {symbols[sid]["path"] for sid in eligible}
    declarations = defaultdict(lambda: defaultdict(list))
    for row in symbols.values():
        if row["path"] in paths:
            declarations[row["path"]][row["name"]].append(row)
    ranks = {d["id"]: rank for rank, d in enumerate(decisions, 1)}
    for row in board._conn.execute("""
        UNWIND $decisions AS decision MATCH (d:Decision {id:decision.id})
        OPTIONAL MATCH (d)-[:DOCUMENTS]->(c:Commit)
        UNWIND decision.paths AS path RETURN decision.id AS id, path, c.sha AS sha
    """, {"decisions": [{"id": d["id"], "paths": sorted(paths.intersection(d["about_paths"]))} for d in decisions]}):
        decision, path = row["id"], row["path"]
        for anchor in _anchors(repo_root, row["sha"] or decision, path):
            match = re.match(r"(?:async def|def|class)\s+(\w+)", anchor["symbol"])
            if not match:
                continue
            candidates = declarations[path][match[1]]
            if "line" in anchor:
                candidates = [candidate for candidate in candidates if candidate["line"] == anchor["line"]]
            if len(candidates) == 1 and candidates[0]["id"] in eligible:
                sid = candidates[0]["id"]
                symbol = sid[len(path) + 2:]
                yield sid, 6 / ranks[decision], "decision", f"decision {decision[:7]} touched {symbol}"


def _also_check(board, paths):
    # A partner can appear once per hit file. Keep its strongest pairwise count.
    with board._tx(write=False):
        pairs = board._co_changes_in_tx(sorted(paths), limit=3 * len(paths), min_shared=2)
    shared = {}
    for pair in pairs:
        shared.setdefault(pair["partner"], pair["shared"])
    return [{"path": path, "shared": count} for path, count in list(shared.items())[:3]]


def _locate(board: Board, repo_root: Path | None, task: str, k: int) -> dict:
    terms = _words(task)
    empty = {"hits": [], "decisions": [], "also_check": []}
    if k <= 0 or not terms:
        return empty
    rows = board._conn.execute("""
        MATCH (s:Symbol) RETURN s.id AS id, s.path AS path, s.name AS name,
                                s.kind AS kind, s.line AS line ORDER BY line, id
    """).data()
    symbols = {row["id"]: row for row in rows}
    lexical, reasons, decision_eligible = _lexical_scores(rows, terms, task)
    if not lexical:
        return empty
    mentions_tests = bool(terms & {"test", "tests", "testing", "pytest", "unittest"})
    weights = {sid: 0.5 if not mentions_tests and {"docs", "tests"}.intersection(Path(symbols[sid]["path"]).parts)
               else 1 for sid in lexical}
    seeds = sorted(lexical, key=lambda sid: (-lexical[sid] * weights[sid], sid))[:15]
    seed_scores = {sid: lexical[sid] * weights[sid] for sid in seeds}
    file_scores = defaultdict(float)
    for sid, score in seed_scores.items():
        path = symbols[sid]["path"]
        file_scores[path] = max(file_scores[path], score)
    decisions = board.recall_decisions(task, k=5)["results"]
    evidence = defaultdict(dict)
    # Bound each kind of graph evidence so many incoming edges cannot drown
    # out a strong lexical match. Unmatched neighbors remain pointers only.
    for hops in (_propagated_hops(board, seed_scores, file_scores),
                 _decision_hops(board, repo_root, decisions, symbols, decision_eligible)):
        for sid, weight, kind, via in hops:
            if sid in lexical:
                evidence[sid][kind] = max(evidence[sid].get(kind, (0, "")), (weight, via))
    scores = {sid: (score + sum(w for w, _ in evidence[sid].values())) * weights[sid]
              for sid, score in lexical.items()}
    winners = sorted(scores, key=lambda sid: (-scores[sid], sid))[:k]
    neighbors = defaultdict(set)
    for row in board._conn.execute("""
        UNWIND $ids AS id MATCH (s:Symbol {id:id})-[:CALLS]-(n:Symbol) WHERE s <> n
        RETURN id, n.id AS neighbor
    """, {"ids": winners}):
        neighbors[row["id"]].add(row["neighbor"].replace("::", ":", 1))

    files = {symbols[sid]["path"] for sid in winners}
    imports = defaultdict(set)
    for row in board._conn.execute("""
        UNWIND $files AS path MATCH (f:File {path:path})-[:IMPORTS]-(g:File) WHERE f <> g
        RETURN DISTINCT path, g.path AS neighbor
    """, {"files": sorted(files)}):
        imports[row["path"]].add(row["neighbor"])
    by_file = defaultdict(list)
    for row in rows:
        if row["path"] in files:
            by_file[row["path"]].append(row)
    ranges = {}
    for path, declarations in by_file.items():
        length = declarations[-1]["line"]
        if repo_root:
            try:
                length = len(_source_file(repo_root, path).read_bytes().splitlines())
            except (OSError, ValueError):
                pass  # The indexed declaration lines are still available.
        ranges.update(_symbol_ranges(declarations, length))
    hits = []
    for sid in winners:
        row = symbols[sid]
        symbol = sid[len(row["path"]) + 2:]
        chain = [reasons[sid]] if sid in reasons else []
        chain.extend(evidence[sid][kind][1] for kind in ("decision", "call", "import") if kind in evidence[sid])
        via = "; ".join(chain) or "matched " + ", ".join(sorted(terms & _words(f"{row['path']} {symbol}")))
        pointers = sorted(neighbors[sid]) + sorted(imports[row["path"]])
        hits.append({"path": row["path"], "symbol": symbol, "kind": row["kind"], "lines": ranges[sid],
                     "via": via[:140], "neighbors": pointers[:3]})
    overlapping = [{"id": d["id"], "summary": d["summary"][:120]}
                   for d in decisions if files.intersection(d["about_paths"])]
    return {"hits": hits, "decisions": overlapping[:2], "also_check": _also_check(board, files)}


def _anchors(repo_root: Path | None, decision_id: str, path: str) -> list[dict[str, Any]]:
    """Where a decision's commit touched this file: enclosing symbol and its current line."""
    sha = decision_id.split("-", 1)[0]
    if repo_root is None or len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
        return []
    key = (sha, path)
    if key in _anchor_cache:
        return _anchor_cache[key]
    out: list[dict[str, Any]] = []
    try:
        diff = subprocess.run(["git", "-C", str(repo_root), "show", "-U0", "--format=", sha, "--", path],
                              capture_output=True, text=True, timeout=10).stdout
        current = (repo_root / path).read_text(errors="replace").splitlines()
    except Exception:
        diff, current = "", []
    import re as _re
    hunks: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        if line.startswith("@@"):
            parts = line.split("@@")
            hunks.append((parts[2].strip() if len(parts) > 2 else "", []))
        elif hunks and line.startswith("+") and not line.startswith("+++"):
            hunks[-1][1].append(line[1:])
    stripped = [t.strip() for t in current]
    seen = set()
    if len(hunks) == 1 and not hunks[0][0] and len(hunks[0][1]) >= len(current) - 2:
        for i, text in enumerate(current):
            m = _re.match(r"(async def|def|class)\s+(\w+)", text)
            if m:
                out.append({"symbol": f"{m.group(1)} {m.group(2)}", "line": i + 1})
                if len(out) >= ANCHOR_LIMIT:
                    break
        hunks = []
    for ctx, added in hunks:
        if ctx.startswith(("from ", "import ")):
            ctx = ""
        at = None
        for text in added:
            probe = text.strip()
            if len(probe) > 8 and probe in stripped:
                at = stripped.index(probe) + 1
                break
        symbol, symbol_line = ctx, None
        if at:
            for i in range(at - 1, -1, -1):
                m = _re.match(r"\s*(async def|def|class)\s+(\w+)", current[i])
                if m:
                    symbol, symbol_line = f"{m.group(1)} {m.group(2)}", i + 1
                    break
        if not symbol:
            continue
        key2 = symbol or f"line {at}"
        if key2 in seen:
            continue
        seen.add(key2)
        anchor: dict[str, Any] = {"symbol": (symbol or "")[:90]} if symbol else {}
        if symbol_line:
            anchor["line"] = symbol_line
        elif at:
            anchor["line"] = at
        out.append(anchor)
        if len(out) >= ANCHOR_LIMIT:
            break
    _anchor_cache[key] = out
    return out


class _AuditedServer(MCPServer):
    """Record dispatch names only when the live evaluation requests a receipt."""

    async def call_tool(self, name, arguments, context=None):
        if path := os.environ.get("AGENTBOARD_TOOL_LOG"):
            with open(path, "a", encoding="utf-8") as audit:
                audit.write(json.dumps(name) + "\n")
        else:
            print(f"AGENTBOARD_MCP_CALL {name}", file=sys.stderr, flush=True)
        return await super().call_tool(name, arguments, context)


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

    v3 = os.environ.get("AGENTBOARD_V3") == "1"
    v2 = V2 or v3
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

    audit = os.environ.get("AGENTBOARD_TOOL_LOG") or os.environ.get("AGENTBOARD_AUDIT_TOOLS") == "1"
    server_type = _AuditedServer if audit else MCPServer
    mcp = server_type(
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
            return _minified(await db_worker.acall(_locate, repo_root, task, k))

        @mcp.tool(structured_output=False)
        async def outline(path: str) -> str:
            """List classes, functions and methods with signature lines and ranges in one repo-relative file."""
            if repo_root is None:
                raise ValueError("outline requires a repository root")
            return _minified(await db_worker.acall(_outline, repo_root, path))

    @mcp.tool(structured_output=False)
    async def why(path: str, depth: int = 0) -> str:
        """Read file decisions (full rationale), supersession, related decision previews, recent commits, claim and tasks.
        Set depth to 1–3 to include decisions on dependencies and dependents with their import or call routes.
        """
        result = _compact_why(await db_worker.acall("why", path, depth))
        if v2:
            for decision in result.get("decisions") or []:
                if anchors := _anchors(repo_root, decision.get("id", ""), result["path"]):
                    decision["anchors"] = anchors
        if v3:
            result["co_changes"] = _compact_co_changes(result.get("co_changes", []))
        return _minified(result)

    async def co_changes(path: str) -> list[dict[str, Any]]:
        """Call before editing a file to learn which other files usually change with it
        and may also need claiming. Returns shared commit counts, ratios and example SHAs."""
        rows = await db_worker.acall("co_changes", path)
        if v2:
            return _compact_co_changes(rows)
        return rows

    if v3:
        co_changes.__doc__ = "List the top three co-change partners. why() already includes them."
    mcp.tool()(co_changes)

    @mcp.tool(structured_output=False)
    async def recall_decisions(query: str, k: int = 5) -> str:
        """Rank decisions using semantic similarity, code symbols, touched files and their importers.
        Returns compact previews: up to 400 rationale characters and three paths per decision.
        For a decision's full rationale and history on a file, call why(path) on one of its about_paths.
        """
        recall = await db_worker.acall("recall_decisions", query, k=k)
        results = [_compact_decision(decision) for decision in recall["results"]]
        if v2:
            for decision in results[:3]:
                for p in decision.get("about_paths") or []:
                    if anchors := _anchors(repo_root, decision["id"], p):
                        decision["anchors"] = {p: anchors[:2]}
                        break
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


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Start the historical E5 MCP tool profile")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--tool-profile", choices=("full", "read"))
    args = parser.parse_args()
    serve(args.db, port=args.port, repo=args.repo, tool_profile=args.tool_profile)
