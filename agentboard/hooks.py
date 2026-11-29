"""Git post-commit hook integration for AgentBoard.

Supports:
- Installing an idempotent `.git/hooks/post-commit` hook that preserves any
  existing hook by chaining it (`post-commit.pre-agentboard`).
- Catching up on missing first-parent commits using their Git authors, task
  references, and changed paths.
- Recording commits via the running AgentBoard MCP HTTP server (using the `mcp`
  client) so the hook never opens the Relate store for writing while the server
  is running, falling back to direct store access only when the server is down.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agentboard.store import Board, DEFAULT_STORE_PATH, fmt_ts

DEFAULT_AGENTBOARD_URL = "http://127.0.0.1:8765"
HOOK_START_MARKER = "# >>> agentboard post-commit hook >>>"
HOOK_END_MARKER = "# <<< agentboard post-commit hook <<<"
CHAINED_HOOK_NAME = "post-commit.pre-agentboard"
HOOK_HISTORY_LIMIT = 20

_BRACKET_TASK_RE = re.compile(r"\[(?P<id>T-[A-Za-z0-9_-]+)\]", re.IGNORECASE)
_TRAILER_TASK_RE = re.compile(r"\bTask:\s*(?P<id>T-[A-Za-z0-9_-]+)\b", re.IGNORECASE)
_PLAIN_TASK_RE = re.compile(r"(?<![\w-])T-\d+(?![\w-])", re.IGNORECASE)


def normalize_mcp_url(url: str) -> str:
    """Normalize an AgentBoard server URL to its MCP endpoint (default `/mcp`)."""
    raw = (url or DEFAULT_AGENTBOARD_URL).strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    parts = urlsplit(raw)
    path = parts.path or ""
    if path in ("", "/"):
        path = "/mcp"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _message_task_ids(message: str) -> set[str]:
    explicit = _BRACKET_TASK_RE.findall(message) + _TRAILER_TASK_RE.findall(message)
    return {"T-" + tid[2:] for tid in explicit or _PLAIN_TASK_RE.findall(message)}


def parse_task_id_from_message(message: str) -> str | None:
    """Extract an unambiguous task ID, preferring explicit tags and trailers."""
    ids = _message_task_ids(message)
    return ids.pop() if len(ids) == 1 else None


def infer_task_id_from_snapshot(
    snapshot: dict[str, Any],
    message: str,
    files: list[str],
    *,
    author: str | None = None,
    allow_file_only: bool = True,
) -> str | None:
    """Prefer the commit message, then an unambiguous claim on its changed paths."""
    tasks = snapshot.get("tasks", [])
    tagged = _message_task_ids(message)
    if tagged:
        if len(tagged) != 1:
            return None
        task_id = tagged.pop()
        return task_id if any(t.get("id") == task_id for t in tasks) else None

    changed = set(files)
    if not changed:
        return None

    claims = snapshot.get("claims", [])
    matching_claims = [
        c for c in claims if isinstance(c, dict) and c.get("path") in changed and c.get("agent")
    ]
    agent_names = {a["name"] for a in snapshot.get("agents", [])}
    if not allow_file_only or author in agent_names:
        matching_claims = [claim for claim in matching_claims if claim["agent"] == author]
    candidates = {
        task["id"]
        for claim in matching_claims
        for task in tasks
        if task.get("status") == "in_progress"
        and task.get("assigned_to") == claim["agent"]
        and claim.get("task_id") in (None, task["id"])
    }
    return candidates.pop() if len(candidates) == 1 else None


def _run_git(args: list[str], repo_path: Path | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_path) if repo_path is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def resolve_git_root(repo_path: Path | None = None) -> Path:
    out = _run_git(["rev-parse", "--show-toplevel"], repo_path=repo_path).strip()
    return Path(out).resolve()


def resolve_git_hooks_dir(repo_path: Path | None = None) -> Path:
    out = _run_git(["rev-parse", "--git-path", "hooks"], repo_path=repo_path).strip()
    base = repo_path.resolve() if repo_path is not None else Path.cwd()
    path = Path(out)
    if not path.is_absolute():
        path = (base / path).resolve()
    return path


def _git_commits(repo_path: Path | None, limit: int, *history_options: str) -> list[dict[str, Any]]:
    """Read a single revision walk so each header and diff belong to the same SHA."""
    log = subprocess.check_output(
        ["git", "log", *history_options, "--root", "--name-only", "-z", "--no-color",
         "--no-show-signature", "--encoding=UTF-8", "--format=%x00%H%x00%cI%x00%an%x00%B",
         f"--max-count={limit}", "HEAD", "--"],
        cwd=repo_path, stderr=subprocess.PIPE,
    )
    # NUL cannot occur in a path. An empty field introduces each commit header,
    # and Git inserts one newline between the message and the first filename.
    fields = iter(log.decode().split("\0")[1:])
    commits = []
    for sha in fields:
        timestamp, author, message = next(fields), next(fields), next(fields)
        files = []
        for name in fields:
            if not name:
                break
            files.append(name if files else name.removeprefix("\n"))
        commits.append({
            "sha": sha,
            "timestamp": timestamp,
            "author": author,
            "message": message.rstrip("\n"),
            "files": files,
        })
    return commits


def read_git_head_commit(repo_path: Path | None = None) -> tuple[str, str, list[str]]:
    commit, = _git_commits(repo_path, 1, "--first-parent", "--diff-merges=first-parent")
    return commit["sha"], commit["message"], commit["files"]


def import_git_history(board: Board, repo_path: Path, limit: int, max_files: int) -> dict[str, int]:
    """Import missing commits reachable from HEAD, without replaying agent activity."""
    head = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=repo_path,
                          stdout=subprocess.DEVNULL)
    if head.returncode == 1:  # Newly initialized repository.
        return {"imported": 0, "files": 0, "skipped_bulk": 0}
    head.check_returncode()
    commits = []
    skipped = 0
    for commit in _git_commits(repo_path, limit, "--no-merges"):
        files = commit["files"]
        # The board's own committed store is not project code; its files always
        # change together and would drown the co-change report.
        project_files = [f for f in files if not f.startswith(".agentboard/")]
        if files and not project_files:
            continue  # a commit that only updated the board store
        files = project_files
        if len(files) > max_files:
            skipped += 1
        else:
            commits.append((commit["sha"], commit["timestamp"], commit["message"], files))

    known = board.read_query(
        "MATCH (c:Commit) WHERE c.sha IN $shas RETURN collect(c.sha) AS shas",
        {"shas": [commit[0] for commit in commits]},
    )
    existing = set(known["rows"][0]["shas"])
    imported = 0
    touched: set[str] = set()
    for sha, timestamp, message, files in reversed(commits):
        if sha in existing:
            continue
        recorded = board.record_commit(
            sha, message, files, source="history", created_at=fmt_ts(datetime.fromisoformat(timestamp)),
        )
        imported += 1
        touched.update(recorded["files"])
    return {"imported": imported, "files": len(touched), "skipped_bulk": skipped}


def _build_hook_script(db_path: str | Path | None = None) -> str:
    py_exe = shlex.quote(sys.executable)
    extra_args = f" --db {shlex.quote(str(db_path))}" if db_path is not None else ""
    return (
        "#!/usr/bin/env sh\n"
        f"{HOOK_START_MARKER}\n"
        "_ab_prev_status=0\n"
        f'_ab_chained="$(dirname "$0")/{CHAINED_HOOK_NAME}"\n'
        'if [ -x "$_ab_chained" ]; then\n'
        '  "$_ab_chained" "$@"\n'
        "  _ab_prev_status=$?\n"
        "fi\n"
        '_ab_log="$(git rev-parse --git-dir)/agentboard-hook.log"\n'
        "if command -v agentboard >/dev/null 2>&1; then\n"
        f"  agentboard hook post-commit{extra_args} 2>>\"$_ab_log\" || echo \"agentboard: commit not recorded, see $_ab_log\" >&2\n"
        "else\n"
        f"  {py_exe} -m agentboard.cli hook post-commit{extra_args} 2>>\"$_ab_log\" || echo \"agentboard: commit not recorded, see $_ab_log\" >&2\n"
        "fi\n"
        "exit $_ab_prev_status\n"
        f"{HOOK_END_MARKER}\n"
    )


def install_post_commit_hook(
    repo_path: Path | None = None,
    *,
    db_path: str | Path | None = None,
    skip_installed: bool = False,
) -> dict[str, Any]:
    """Install `.git/hooks/post-commit` idempotently, chaining any pre-existing hook."""
    hooks_dir = resolve_git_hooks_dir(repo_path)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "post-commit"
    chained_path = hooks_dir / CHAINED_HOOK_NAME

    already_installed = False
    chained = chained_path.exists()

    if hook_path.exists():
        existing_text = hook_path.read_text(encoding="utf-8", errors="replace")
        if HOOK_START_MARKER in existing_text:
            already_installed = True
        else:
            if chained_path.exists() or chained_path.is_symlink():
                raise FileExistsError(f"Cannot chain {hook_path}: {chained_path} already exists")
            shutil.move(str(hook_path), str(chained_path))
            # Ensure the chained original hook remains executable.
            mode = chained_path.stat().st_mode
            chained_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            chained = True

    if not (skip_installed and already_installed):
        script = _build_hook_script(db_path=db_path)
        hook_path.write_text(script, encoding="utf-8")
        hook_path.chmod(0o755)

    return {
        "hook_path": str(hook_path),
        "chained": chained,
        "chained_path": str(chained_path) if chained else None,
        "already_installed": already_installed,
    }


def _extract_tool_json(result: Any) -> Any:
    """Extract JSON dict/list from an MCP CallToolResult."""
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and "result" in structured and len(structured) == 1:
            return structured["result"]
        return structured
    content = getattr(result, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
    return None


def _is_tcp_reachable(mcp_url: str, timeout: float = 0.75) -> bool:
    """Fast TCP probe to avoid waiting when the local AgentBoard server is not running."""
    parts = urlsplit(mcp_url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _build_mcp_http_client(mcp_url: str) -> Any:
    """Build an httpx2 AsyncClient; disable env proxy for loopback URLs."""
    parts = urlsplit(mcp_url)
    is_loopback = parts.hostname in ("127.0.0.1", "localhost", "::1")
    try:
        import httpx2
    except ImportError:  # pragma: no cover
        return None
    return httpx2.AsyncClient(
        trust_env=not is_loopback,
        timeout=httpx2.Timeout(connect=1.5, read=10.0, write=10.0, pool=10.0),
    )


def _missing_commit_args(
    history: list[dict[str, Any]],
    snapshot: dict[str, Any],
    known: dict[str, Any],
    *,
    queued: bool = False,
) -> list[dict[str, Any]]:
    """Stop at the first stored SHA, then write parents before children for safe retries."""
    missing = []
    for commit in history:
        if commit["sha"] in known:
            break
        missing.append(commit)

    # Keep changed-file inference for a single live commit from a shared Git
    # identity. During catch-up or replay, claims alone cannot identify its author.
    allow_file_only = len(missing) == 1 and not queued
    args = []
    for commit in reversed(missing):
        message = commit.get("message", "")
        files = commit.get("files", [])
        # Legacy queue entries have no author to credit in the activity feed.
        author = commit.get("author", "")
        task_id = infer_task_id_from_snapshot(
            snapshot, message, files, author=author,
            allow_file_only=allow_file_only,
        )
        args.append({
            "sha": commit["sha"],
            "message": message,
            "files": files,
            "task_id": task_id,
            "agent": author,
            "source": "hook",
        })
    return args


def _changed_paths(commits: list[dict[str, Any]]) -> list[str]:
    return sorted({p for commit in commits for p in commit["files"]})


async def _record_commit_via_mcp_async(mcp_url: str, history: list[dict[str, Any]]) -> dict[str, Any]:
    http_client = _build_mcp_http_client(mcp_url)
    if http_client is not None:
        async with http_client:
            return await _run_mcp_record_commit(mcp_url, http_client, history)
    return await _run_mcp_record_commit(mcp_url, None, history)


async def _run_mcp_record_commit(
    mcp_url: str, http_client: Any, history: list[dict[str, Any]],
) -> dict[str, Any]:
    async with streamable_http_client(mcp_url, http_client=http_client) as streams:
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            snap_res = await session.call_tool("board_snapshot", {})
            if getattr(snap_res, "isError", False):
                raise RuntimeError(f"MCP board_snapshot failed: {snap_res}")
            snapshot = _extract_tool_json(snap_res) or {}
            known = {c["sha"]: c for c in snapshot["commits"]}
            missing = _missing_commit_args(history, snapshot, known)
            indexed = await session.call_tool("index_code", {"paths": _changed_paths(missing or history[:1])})
            if indexed.is_error:
                raise RuntimeError(f"MCP index_code failed: {indexed}")
            for args in missing:
                rec_res = await session.call_tool("record_commit", args)
                if getattr(rec_res, "isError", False):
                    raise RuntimeError(f"MCP record_commit failed: {rec_res}")
                known[args["sha"]] = _extract_tool_json(rec_res)
            return {**known[history[0]["sha"]], "via": "mcp", "server_url": mcp_url}


def _is_connection_error(exc: BaseException) -> bool:
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    cls_name = type(exc).__name__.lower()
    if any(tok in cls_name for tok in ("connect", "timeout", "http", "transport", "network")):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return all(_is_connection_error(sub) for sub in exc.exceptions)
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        return _is_connection_error(cause)
    return False


# Runtime sidecars live next to the store, namespaced by the store's own name so
# two boards in one directory never share them: `.agentboard/board.server.json`,
# `.agentboard/board.pending.jsonl` (+ `.draining`, `.rejected`, `.lock`).
SERVER_INFO_SUFFIX = ".server.json"
PENDING_SUFFIX = ".pending.jsonl"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _sidecar(store_path: str | Path, suffix: str) -> Path:
    p = Path(store_path)
    return p.parent / f"{p.name}{suffix}"


def server_info_path(store_path: str | Path) -> Path:
    return _sidecar(store_path, SERVER_INFO_SUFFIX)


def pending_queue_path(store_path: str | Path) -> Path:
    return _sidecar(store_path, PENDING_SUFFIX)


def _canonical(store_path: str | Path) -> str:
    return str(Path(store_path).resolve())


def format_server_url(host: str, port: int, path: str = "/mcp") -> str:
    """Advertised loopback URL for a bind host, bracketing IPv6 literals."""
    if host in ("", "0.0.0.0"):
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}{path}"


def write_server_info(store_path: str | Path, url: str) -> Path:
    """Atomically publish where the server owning this store listens."""
    info_path = server_info_path(store_path)
    info_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = info_path.with_name(f"{info_path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps({"url": url, "pid": os.getpid(), "store": _canonical(store_path)}),
        encoding="utf-8",
    )
    tmp.replace(info_path)
    return info_path


def clear_server_info(store_path: str | Path) -> None:
    """Remove the discovery file only if this process published it."""
    info_path = server_info_path(store_path)
    try:
        data = json.loads(info_path.read_text(encoding="utf-8"))
        if data.get("pid") == os.getpid():
            info_path.unlink()
    except (OSError, ValueError):
        pass


def read_server_url(store_path: str | Path) -> str | None:
    """Trusted discovery: loopback only, and only for this exact store."""
    try:
        data = json.loads(server_info_path(store_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    url = data.get("url")
    if not url or data.get("store") != _canonical(store_path):
        return None
    try:
        host = urlsplit(str(url)).hostname
    except ValueError:
        return None
    return str(url) if host in _LOOPBACK_HOSTS else None


def server_store(mcp_url: str, timeout: float = 1.5) -> dict[str, Any]:
    """Read the live server's store and repository identity."""
    import urllib.request

    parts = urlsplit(mcp_url)
    snap_url = urlunsplit((parts.scheme, parts.netloc, "/api/snapshot", "", ""))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(snap_url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}
    store = data.get("store") if isinstance(data, dict) else None
    return store if isinstance(store, dict) else {}


def _server_owns_store(mcp_url: str, store_path: str | Path, timeout: float = 1.5) -> bool:
    store = server_store(mcp_url, timeout)
    return store.get("abs_path") == _canonical(store_path) and not store.get("read_only")


class _QueueLock:
    """Interprocess lock shared by hook appends and server drains."""

    def __init__(self, store_path: str | Path) -> None:
        self.path = _sidecar(store_path, PENDING_SUFFIX + ".lock")
        self._fh: Any = None

    def __enter__(self) -> "_QueueLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a+")
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover - non-POSIX
            pass
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except ImportError:  # pragma: no cover
            pass
        self._fh.close()


def queue_pending_commit(store_path: str | Path, sha: str, message: str, files: list[str]) -> Path:
    """Durably append a commit the hook could not record; the server ingests it later."""
    return _append_pending(store_path, {"sha": sha, "message": message, "files": files})


def _append_pending(store_path: str | Path, entry: dict[str, Any]) -> Path:
    pending = pending_queue_path(store_path)
    with _QueueLock(store_path):
        with pending.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return pending


def _valid_entry(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("sha"), str)
        and bool(entry["sha"].strip())
        and isinstance(entry.get("author", ""), str)
        and isinstance(entry.get("message", ""), str)
        and isinstance(entry.get("files", []), list)
        and all(isinstance(f, str) for f in entry.get("files", []))
    )


def drain_pending_commits(board: Board, store_path: str | Path) -> list[dict[str, Any]]:
    """Record queued commits into an open writable board, then clear the queue.

    The batch is claimed as `.draining` under the queue lock and only removed
    after `board.flush()` succeeds, so a crash mid-drain is retried next time.
    Malformed lines go to `.rejected` instead of blocking later commits.
    """
    pending = pending_queue_path(store_path)
    draining = _sidecar(store_path, PENDING_SUFFIX + ".draining")
    rejected = _sidecar(store_path, PENDING_SUFFIX + ".rejected")
    with _QueueLock(store_path):
        if pending.exists():
            if draining.exists():  # finish a crashed batch together with new entries
                with draining.open("a", encoding="utf-8") as out:
                    out.write(pending.read_text(encoding="utf-8"))
                pending.unlink()
            else:
                pending.replace(draining)
        if not draining.exists():
            return []
        lines = draining.read_text(encoding="utf-8").splitlines()

    histories: list[tuple[list[dict[str, Any]], str | None]] = []
    bad: list[str] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            bad.append(line)
            continue
        # Older hooks queued one commit per line. New hooks queue a whole
        # walk so the writer can apply the stored-SHA boundary when it drains.
        history = entry.get("history", [entry]) if isinstance(entry, dict) else None
        repo = entry.get("repo") if isinstance(entry, dict) else None
        if (isinstance(history, list) and history and all(_valid_entry(c) for c in history)
                and (repo is None or isinstance(repo, str))):
            histories.append((history, repo))
        else:
            bad.append(line)

    recorded: list[dict[str, Any]] = []
    if histories:
        snapshot = board.board_snapshot()
        known = {c["sha"]: c for c in snapshot["commits"]}
        for history, repo in histories:
            missing = _missing_commit_args(history, snapshot, known, queued=True)
            if repo and Path(repo).is_dir():
                board.index_code(_changed_paths(missing or history[:1]), repo=repo)
            for args in missing:
                commit = board.record_commit(**args)
                recorded.append(commit)
                known[commit["sha"]] = commit
        board.flush()
    with _QueueLock(store_path):
        if bad:
            with rejected.open("a", encoding="utf-8") as out:
                out.write("\n".join(bad) + "\n")
        draining.unlink(missing_ok=True)
    return recorded


def _is_store_locked(exc: BaseException) -> bool:
    return "locked" in str(exc).lower()


def run_post_commit(
    repo_path: Path | None = None,
    *,
    store_path: str | Path | None = None,
    server_url: str | None = None,
) -> dict[str, Any]:
    """Record missing first-parent commits via MCP, the direct store, or the queue.

    The server URL comes from, in order: the explicit argument, AGENTBOARD_URL,
    the `.agentboard/<store>.server.json` file the server writes at startup
    (loopback only, verified to own this store), then the default port (verified).
    Agent shells often drop environment variables, so the discovery file keeps
    commits from silently missing the board.
    """
    root = resolve_git_root(repo_path)
    history = _git_commits(root, HOOK_HISTORY_LIMIT, "--first-parent", "--diff-merges=first-parent", "--no-renames")
    head = history[0]

    if store_path is not None:
        db_path = Path(store_path)
    elif os.environ.get("AGENTBOARD_DB"):
        db_path = Path(os.environ["AGENTBOARD_DB"])
    else:
        db_path = root / DEFAULT_STORE_PATH

    # Explicit and env URLs are the caller's choice and trusted as given.
    # Discovered/default URLs must prove they own this exact store first.
    candidates: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for url, trusted in (
        (server_url, True),
        (os.environ.get("AGENTBOARD_URL"), True),
        (read_server_url(db_path), False),
        (DEFAULT_AGENTBOARD_URL, False),
    ):
        if not url:
            continue
        try:
            norm = normalize_mcp_url(url)
            urlsplit(norm).port
        except ValueError:
            continue
        if norm in seen:
            continue
        seen.add(norm)
        candidates.append((norm, trusted))

    for mcp_url, trusted in candidates:
        if not _is_tcp_reachable(mcp_url):
            continue
        if not trusted and not _server_owns_store(mcp_url, db_path):
            continue
        try:
            return asyncio.run(_record_commit_via_mcp_async(mcp_url, history))
        except BaseException as exc:
            if not _is_connection_error(exc):
                raise

    # No server answered: open the store directly, unless a writer holds it.
    try:
        with Board.open(db_path) as board:
            drain_pending_commits(board, db_path)
            snapshot = board.board_snapshot()
            known = {c["sha"]: c for c in snapshot["commits"]}
            missing = _missing_commit_args(history, snapshot, known)
            board.index_code(_changed_paths(missing or history[:1]), repo=root)
            for args in missing:
                known[args["sha"]] = board.record_commit(**args)
            recorded = known[head["sha"]]
            board.flush()
    except Exception as exc:
        if not _is_store_locked(exc):
            raise
        queued = _append_pending(db_path, {"history": history, "repo": str(root)})
        return {
            **head,
            "task_id": parse_task_id_from_message(head["message"]),
            "via": "queued",
            "queue_path": str(queued),
        }

    return {**recorded, "via": "direct", "store_path": str(db_path)}
