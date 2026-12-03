"""Relate-backed coordination graph store for AgentBoard."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import tempfile
import uuid
from collections import defaultdict
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator

import relate

from agentboard import codegraph, decision_recall
from agentboard.embeddings import (
    Embedder,
    cosine_similarity_01,
    decision_embedding_text,
    get_default_embedder,
)

DEFAULT_STORE_PATH = Path(".agentboard") / "board"
SCHEMA_PATH = Path(__file__).with_name("schema.cypher")
DECISION_VECTOR_INDEX = "decision_embedding_idx"
VALID_TASK_STATUSES = frozenset({"todo", "in_progress", "blocked", "done"})
DEFAULT_CLAIM_MINUTES = 30.0
DEFAULT_LEASE_SECONDS = 600
MAX_QUERY_LIMIT = 200

_WRITE_KEYWORD_RE = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|ALTER|LOAD\s+CSV|FOREACH)\b",
    re.IGNORECASE,
)
_STRING_OR_COMMENT_RE = re.compile(
    r"//[^\n]*|/\*.*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:``|[^`])*`",
    re.DOTALL,
)


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


def fmt_ts(dt: datetime) -> str:
    """Format a datetime as fixed-width UTC ISO-8601 for exact string ordering."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clean_list(values: list[Any] | None) -> list[Any]:
    return [v for v in (values or []) if v is not None]


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _file_path(path: str) -> str:
    normalized = posixpath.normpath(path)
    if (
        posixpath.isabs(normalized)
        or PureWindowsPath(path).is_absolute()
        or normalized in (".", "..")
        or normalized.startswith("../")
    ):
        raise ValueError(f"Expected a repository-relative file path, got {path!r}")
    return normalized


def _file_paths(paths: list[str]) -> list[str]:
    return _dedupe_preserve_order([_file_path(path) for path in paths if path])


def _downstream(task_id: str, dependents: dict[str, list[str]]) -> list[str]:
    # A task may be reachable by multiple dependency chains or be part of a cycle.
    seen = {task_id}
    pending = [task_id]
    while pending:
        for child in dependents.get(pending.pop(), ()):
            if child not in seen:
                seen.add(child)
                pending.append(child)
    seen.remove(task_id)
    return sorted(seen)


def _strip_cypher_literals(cypher: str) -> str:
    return _STRING_OR_COMMENT_RE.sub(" ", cypher)


def _to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _to_jsonable(value.to_dict())
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return value.isoformat()
    if hasattr(value, "text"):
        return str(value.text)
    return str(value)


class Board:
    """Typed wrapper over a Relate connection representing the shared AgentBoard."""

    def __init__(
        self,
        conn: relate.Connection,
        *,
        read_only: bool = False,
        embedder: Embedder | None = None,
        lease_seconds: int | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._conn = conn
        self._close = conn.close
        self._read_only = read_only
        self._embedder = embedder if embedder is not None else get_default_embedder()
        self._clock = clock
        self._event_seq = 0
        if read_only and lease_seconds is None:
            # The CLI and read-only dashboard must use the writer's lease length.
            policy = conn.execute("MATCH (p:LeasePolicy) RETURN p.seconds AS seconds").fetchone()
            if policy:
                lease_seconds = policy["seconds"]
        self.lease_seconds = (
            int(os.environ.get("AGENTBOARD_LEASE_SECONDS", DEFAULT_LEASE_SECONDS))
            if lease_seconds is None else lease_seconds
        )
        if self.lease_seconds < 0:
            raise ValueError("lease_seconds must be non-negative")
        if not read_only:
            self.apply_schema()
            self._ensure_vector_index()
            self._conn.autocommit = False
            with self._tx():
                self._conn.execute("MERGE (p:LeasePolicy {name: 'agent'}) SET p.seconds = $seconds",
                                   {"seconds": self.lease_seconds})
                # Start a single grace period for agents in pre-lease stores.
                self._conn.execute("MATCH (a:Agent) WHERE a.last_seen IS NULL SET a.last_seen = $now",
                                   {"now": fmt_ts(self._clock())})
            self.backfill_embeddings()
            self._event_seq = self._load_max_event_seq()

        # Older stores may link claims and history to noncanonical File nodes.
        # New writes use canonical paths, so these aliases only need loading once.
        self._path_aliases: dict[str, list[str]] = defaultdict(list)
        with self._tx(write=False):
            for row in self._conn.execute("MATCH (f:File) RETURN f.path AS path").fetchall():
                raw = row["path"]
                try:
                    path = _file_path(raw)
                except ValueError:
                    continue
                if path != raw:
                    self._path_aliases[path].append(raw)

    def _stored_paths(self, paths: list[str]) -> list[str]:
        return paths + [alias for path in paths for alias in self._path_aliases.get(path, ())]

    @classmethod
    def open(
        cls,
        path: str | Path = DEFAULT_STORE_PATH,
        *,
        read_only: bool = False,
        embedder: Embedder | None = None,
        lease_seconds: int | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> "Board":
        """Open (or create with JSON snapshot codec) a directory store."""
        store_path = str(path)
        if store_path != ":memory:" and not store_path.endswith(".rl") and not read_only:
            parent = Path(store_path).parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
            os.environ["RELATE_SNAPSHOT_FORMAT"] = "json"
        with ExitStack() as resources:
            try:
                conn = relate.connect(store_path, read_only=read_only)
            except relate.OperationalError as exc:
                source = Path(store_path)
                if not (read_only and "read-only open requires an existing database" in str(exc)
                        and (source / "manifest.json").is_file() and (source / "graph.json").is_file()
                        and not (source / ".relate.lock").exists()):
                    raise
                # Git snapshots omit process markers. Let Relate create them on
                # a private copy, then give the caller a read-only connection.
                tmp = resources.enter_context(tempfile.TemporaryDirectory(prefix="agentboard-read-"))
                copy = shutil.copytree(source, Path(tmp) / "board")
                relate.connect(str(copy)).close()
                conn = relate.connect(str(copy), read_only=True)
            resources.callback(conn.close)
            board = cls(conn, read_only=read_only, embedder=embedder, lease_seconds=lease_seconds, clock=clock)
            board._close = resources.pop_all().close
            return board

    @property
    def embedder(self) -> Embedder:
        return self._embedder

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def closed(self) -> bool:
        return self._conn.closed

    def clear(self) -> None:
        """Remove all graph data under the store's writer lock."""
        with self._tx():
            self._conn.execute("MATCH (n) WHERE NOT n:LeasePolicy DETACH DELETE n")
        self._event_seq = 0
        self._path_aliases.clear()

    def flush(self) -> None:
        """Checkpoint the store to disk (no-op for :memory: or read-only)."""
        self._conn.flush()

    def close(self) -> None:
        """Checkpoint and close the underlying Relate connection."""
        self._close()

    def __enter__(self) -> "Board":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def apply_schema(self) -> None:
        """Idempotently apply schema constraints and indexes from schema.cypher."""
        if self._read_only:
            return
        raw = SCHEMA_PATH.read_text(encoding="utf-8")
        statements = [
            stmt.strip()
            for stmt in raw.split(";")
            if stmt.strip() and not all(
                line.strip().startswith("//") or not line.strip()
                for line in stmt.strip().splitlines()
            )
        ]
        prev_autocommit = self._conn.autocommit
        self._conn.autocommit = True
        try:
            for stmt in statements:
                self._conn.execute(stmt)
        finally:
            self._conn.autocommit = prev_autocommit

    def _ensure_vector_index(self) -> None:
        """Ensure the Relate vector index on Decision.embedding matches embedder dimensions."""
        if self._read_only:
            return
        dim = int(self._embedder.dimensions)
        prev_autocommit = self._conn.autocommit
        self._conn.autocommit = True
        try:
            rows = self._conn.execute(
                """
                SHOW INDEXES YIELD name, type, options
                WHERE name = $name
                RETURN name, type, options
                """,
                {"name": DECISION_VECTOR_INDEX},
            ).fetchall()
            needs_create = not rows
            if rows:
                options = rows[0]["options"] or {}
                cfg = options.get("indexConfig", {}) if isinstance(options, dict) else {}
                existing_dim = cfg.get("vector.dimensions")
                if existing_dim is None or int(existing_dim) != dim:
                    self._conn.execute(f"DROP INDEX {DECISION_VECTOR_INDEX} IF EXISTS")
                    needs_create = True
            if needs_create:
                self._conn.execute(
                    f"CREATE VECTOR INDEX {DECISION_VECTOR_INDEX} IF NOT EXISTS "
                    f"FOR (d:Decision) ON (d.embedding) "
                    f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, "
                    f"`vector.similarity_function`: 'cosine'}}}}"
                )
        finally:
            self._conn.autocommit = prev_autocommit

    def backfill_embeddings(self) -> int:
        """Populate or refresh Decision.embedding for existing decisions missing valid vectors."""
        if self._read_only:
            return 0
        dim = int(self._embedder.dimensions)
        with self._tx(write=False):
            rows = self._conn.execute(
                """
                MATCH (d:Decision)
                RETURN d.id AS id,
                       d.summary AS summary,
                       d.rationale AS rationale,
                       d.embedding IS NOT NULL AS has_embedding,
                       CASE WHEN d.embedding IS NOT NULL
                            THEN vector_dimension_count(d.embedding)
                            ELSE 0
                       END AS emb_dim
                """
            ).fetchall()

        missing = [
            {
                "id": r["id"],
                "text": decision_embedding_text(r["summary"] or "", r["rationale"] or ""),
            }
            for r in rows
            if not r["has_embedding"] or int(r["emb_dim"]) != dim
        ]
        if not missing:
            return 0

        vectors = self._embedder.embed_many([item["text"] for item in missing])
        payload = [
            {"id": item["id"], "embedding": vec}
            for item, vec in zip(missing, vectors)
        ]
        with self._tx(write=True):
            self._conn.execute(
                f"""
                UNWIND $items AS item
                MATCH (d:Decision {{id: item.id}})
                SET d.embedding = vector(item.embedding, {dim}, FLOAT32)
                """,
                {"items": payload},
            )
        return len(payload)

    @contextmanager
    def _tx(self, *, write: bool = True) -> Iterator[None]:
        if self._read_only:
            if write:
                raise RuntimeError("Cannot perform write operation on a read-only board")
            yield
            return
        self._conn.autocommit = False
        try:
            yield
            if write:
                self._conn.commit()
            else:
                self._conn.rollback()
        except BaseException:
            self._conn.rollback()
            raise

    def _load_max_event_seq(self) -> int:
        with self._tx(write=False):
            row = self._conn.execute(
                "MATCH (e:Event) RETURN coalesce(max(e.seq), 0) AS max_seq"
            ).single()
            return int(row["max_seq"] or 0)

    def _record_event(
        self,
        kind: str,
        *,
        agent: str | None = None,
        summary: str = "",
        details: dict[str, Any] | None = None,
        ts: str | None = None,
    ) -> dict[str, Any]:
        """Persist an append-only Event node inside the current write transaction."""
        self._event_seq += 1
        seq = self._event_seq
        event_id = f"E-{seq:06d}-{uuid.uuid4().hex[:6]}"
        event_ts = ts or fmt_ts(self._clock())
        payload = details or {}
        details_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._conn.execute(
            """
            CREATE (e:Event {
                id: $id,
                seq: $seq,
                ts: $ts,
                kind: $kind,
                agent: $agent,
                summary: $summary,
                details_json: $details_json
            })
            """,
            {
                "id": event_id,
                "seq": seq,
                "ts": event_ts,
                "kind": kind,
                "agent": agent or "",
                "summary": summary,
                "details_json": details_json,
            },
        )
        return {
            "id": event_id,
            "seq": seq,
            "ts": event_ts,
            "kind": kind,
            "agent": agent,
            "summary": summary,
            "details": payload,
        }

    def list_events(
        self,
        since: str | int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return persisted activity feed events after an optional seq or ISO timestamp cursor."""
        capped = max(1, min(int(limit), 500))
        since_seq: int | None = None
        since_ts: str | None = None
        if since is not None and str(since).strip() != "":
            raw_since = str(since).strip()
            if isinstance(since, int) or raw_since.isdigit():
                since_seq = int(raw_since)
            else:
                since_ts = raw_since

        with self._tx(write=False):
            if since_seq is not None:
                rows = self._conn.execute(
                    """
                    MATCH (e:Event)
                    WHERE e.seq > $since_seq
                    RETURN e.id AS id, e.seq AS seq, e.ts AS ts, e.kind AS kind,
                           e.agent AS agent, e.summary AS summary,
                           e.details_json AS details_json
                    ORDER BY e.seq ASC, e.ts ASC, e.id ASC
                    LIMIT $limit
                    """,
                    {"since_seq": since_seq, "limit": capped},
                ).fetchall()
            elif since_ts is not None:
                rows = self._conn.execute(
                    """
                    MATCH (e:Event)
                    WHERE e.ts > $since_ts
                    RETURN e.id AS id, e.seq AS seq, e.ts AS ts, e.kind AS kind,
                           e.agent AS agent, e.summary AS summary,
                           e.details_json AS details_json
                    ORDER BY e.seq ASC, e.ts ASC, e.id ASC
                    LIMIT $limit
                    """,
                    {"since_ts": since_ts, "limit": capped},
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    MATCH (e:Event)
                    RETURN e.id AS id, e.seq AS seq, e.ts AS ts, e.kind AS kind,
                           e.agent AS agent, e.summary AS summary,
                           e.details_json AS details_json
                    ORDER BY e.seq DESC, e.ts DESC, e.id DESC
                    LIMIT $limit
                    """,
                    {"limit": capped},
                ).fetchall()
                rows = list(reversed(rows))

            max_row = self._conn.execute(
                """
                MATCH (e:Event)
                RETURN coalesce(max(e.seq), 0) AS latest_seq,
                       max(e.ts) AS latest_ts
                """
            ).single()

        events: list[dict[str, Any]] = []
        for r in rows:
            raw_details = r["details_json"]
            try:
                details = json.loads(raw_details) if raw_details else {}
            except (TypeError, ValueError):
                details = {}
            events.append(
                {
                    "id": r["id"],
                    "seq": int(r["seq"] or 0),
                    "ts": r["ts"],
                    "kind": r["kind"],
                    "agent": r["agent"] or None,
                    "summary": r["summary"] or "",
                    "details": details,
                }
            )

        return {
            "events": events,
            "count": len(events),
            "latest_seq": int(max_row["latest_seq"] or 0),
            "latest_ts": max_row["latest_ts"],
        }

    def register_agent(self, name: str) -> dict[str, Any]:
        """Register an agent idempotently."""
        self.heartbeat(name)
        return {"name": name}

    def heartbeat(self, agent: str) -> dict[str, str]:
        """Renew the caller's lease, including when it has no current assignment."""
        now = fmt_ts(self._clock())
        with self._tx():
            self._touch_agent(agent, now)
        return {"agent": agent, "last_seen": now}

    def _touch_agent(self, agent: str, now: str) -> None:
        if not agent or not agent.strip():
            raise ValueError("Agent name must be non-empty")
        self._conn.execute(
            "MERGE (a:Agent {name: $agent}) SET a.last_seen = $now",
            {"agent": agent, "now": now},
        )

    def reclaim_stale(self, agent: str | None = None) -> dict[str, Any]:
        """Release stale owners' work. Supply an owner name to limit the sweep."""
        with self._tx():
            return {"reclaimed": self._reclaim_stale(self._clock(), agent)}

    def _reclaim_stale(self, now: datetime, agent: str | None = None) -> list[dict[str, Any]]:
        cutoff = fmt_ts(now - timedelta(seconds=self.lease_seconds))
        owners = self._conn.execute(
            """
            MATCH (a:Agent)
            WHERE a.last_seen < $cutoff AND ($agent IS NULL OR a.name = $agent)
              AND (EXISTS { MATCH (a)<-[:ASSIGNED_TO]-(:Task {status: 'in_progress'}) }
                OR EXISTS { MATCH (a)-[:CLAIMS]->(:File) })
            RETURN a.name AS name, a.last_seen AS last_seen ORDER BY name
            """,
            {"cutoff": cutoff, "agent": agent},
        ).fetchall()

        now_iso = fmt_ts(now)
        reclaimed = []
        for owner in owners:
            name = owner["name"]
            last_seen = datetime.fromisoformat(owner["last_seen"])
            idle = (datetime.fromisoformat(now_iso) - last_seen).total_seconds()
            tasks = self._conn.execute(
                """
                MATCH (t:Task {status: 'in_progress'})-[r:ASSIGNED_TO]->(:Agent {name: $name})
                DELETE r
                SET t.status = 'todo', t.reclaimed_from = $name, t.idle_seconds = $idle
                RETURN t.id AS id ORDER BY id
                """,
                {"name": name, "idle": idle},
            ).fetchall()
            claims = self._conn.execute(
                """
                MATCH (:Agent {name: $name})-[r:CLAIMS]->(f:File)
                DELETE r RETURN f.path AS path ORDER BY path
                """,
                {"name": name},
            ).fetchall()
            details = {
                "previous_owner": name, "idle_seconds": idle,
                "task_ids": [t["id"] for t in tasks], "paths": [c["path"] for c in claims],
            }
            self._record_event(
                "reclaim", agent=name, details=details, ts=now_iso,
                summary=f"Reclaimed {len(tasks)} task(s) and {len(claims)} file claim(s) from {name}",
            )
            reclaimed.append(details)
        return reclaimed

    def plan_tasks(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Create or update a batch of tasks with optional depends_on and touches."""
        prepared: list[dict[str, Any]] = []
        now_iso = fmt_ts(self._clock())
        for spec in tasks:
            title = spec.get("title")
            if not title or not str(title).strip():
                raise ValueError("Each task requires a non-empty 'title'")
            status = spec.get("status")
            if "status" in spec and status not in VALID_TASK_STATUSES:
                raise ValueError(
                    f"Invalid task status {status!r}; expected one of {sorted(VALID_TASK_STATUSES)}"
                )
            task_id = spec.get("id") or f"T-{uuid.uuid4().hex[:8]}"
            depends_on = _dedupe_preserve_order(list(spec.get("depends_on") or []))
            touches = _file_paths(
                list(spec.get("touches") or spec.get("files") or [])
            )
            assigned_to = spec.get("assigned_to")
            prepared.append(
                {
                    "id": str(task_id),
                    "title": str(title),
                    "status": status,
                    "created_at": str(spec.get("created_at") or now_iso),
                    "depends_on": depends_on,
                    "touches": touches,
                    "assigned_to": str(assigned_to) if assigned_to else None,
                }
            )

        results: list[dict[str, Any]] = []
        with self._tx(write=True):
            for item in prepared:
                row = self._conn.execute(
                    """
                    MERGE (t:Task {id: $id})
                    ON CREATE SET t.title = $title,
                                  t.status = coalesce($status, 'todo'),
                                  t.created_at = $created_at
                    ON MATCH SET t.title = $title,
                                 t.status = coalesce($status, t.status)
                    RETURN t.id AS id, t.title AS title,
                           t.status AS status, t.created_at AS created_at
                    """,
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "status": item["status"],
                        "created_at": item["created_at"],
                    },
                ).single()

                if item["touches"]:
                    self._conn.execute(
                        """
                        MATCH (t:Task {id: $id})
                        UNWIND $paths AS path
                        MERGE (f:File {path: path})
                        MERGE (t)-[:TOUCHES]->(f)
                        """,
                        {"id": item["id"], "paths": item["touches"]},
                    )

                if item["assigned_to"]:
                    self._conn.execute(
                        """
                        MATCH (t:Task {id: $id})
                        OPTIONAL MATCH (t)-[old:ASSIGNED_TO]->(:Agent)
                        DELETE old
                        WITH t
                        MERGE (a:Agent {name: $agent})
                        ON CREATE SET a.last_seen = $now
                        CREATE (t)-[:ASSIGNED_TO]->(a)
                        REMOVE t.reclaimed_from, t.idle_seconds
                        """,
                        {"id": item["id"], "agent": item["assigned_to"], "now": now_iso},
                    )

                results.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "status": row["status"],
                        "created_at": row["created_at"],
                        "depends_on": item["depends_on"],
                        "touches": item["touches"],
                        "assigned_to": item["assigned_to"],
                    }
                )

            for item in prepared:
                for dep_id in item["depends_on"]:
                    if dep_id == item["id"]:
                        raise ValueError(f"Task cannot depend on itself (cycle: {dep_id} -> {dep_id})")
                    endpoints = {"id": item["id"], "dep_id": dep_id}
                    edge = self._conn.execute(
                        """
                        MATCH (t:Task {id: $id}), (dep:Task {id: $dep_id})
                        MERGE (t)-[:DEPENDS_ON]->(dep)
                        RETURN dep.id AS dep_id
                        """,
                        endpoints,
                    )
                    if not edge.fetchone():
                        raise ValueError(f"Dependency task not found: {dep_id}")
                    if edge.stats["relationships_created"]:
                        cycle = self._conn.execute(
                            """
                            MATCH (dep:Task {id: $dep_id}), (t:Task {id: $id})
                            MATCH path = shortestPath((dep)-[:DEPENDS_ON*]->(t))
                            RETURN [node IN nodes(path) | node.id] AS ids
                            """,
                            endpoints,
                        ).fetchone()
                        if cycle:
                            raise ValueError("Dependency cycle: " + " -> ".join([*cycle["ids"], dep_id]))

        return results

    def _assign_task(self, agent: str, task_id: str) -> None:
        self._conn.execute(
            """
            MATCH (t:Task {id: $task_id})
            OPTIONAL MATCH (t)-[old:ASSIGNED_TO]->(:Agent)
            DELETE old
            WITH t
            MERGE (a:Agent {name: $agent})
            CREATE (t)-[:ASSIGNED_TO]->(a)
            SET t.status = 'in_progress'
            REMOVE t.reclaimed_from, t.idle_seconds
            """,
            {"task_id": task_id, "agent": agent},
        )

    def take_task(self, agent: str, task_id: str) -> dict[str, Any]:
        """Assign a task to an agent and mark it in_progress."""
        self.heartbeat(agent)
        with self._tx(write=True):
            rows = self._conn.execute(
                """
                MATCH (t:Task {id: $task_id})
                OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(holder:Agent)
                RETURN t.id AS id, t.title AS title, t.status AS status,
                       t.created_at AS created_at, holder.name AS holder
                """,
                {"task_id": task_id},
            ).fetchall()
            if not rows:
                raise ValueError(f"Task not found: {task_id}")
            task_row = rows[0]
            holder = task_row["holder"]
            done = task_row["status"] == "done"
            if done or (holder is not None and holder != agent):
                return {
                    "ok": False,
                    "reason": "already_done" if done else "already_assigned",
                    "holder": holder,
                    "task_id": task_row["id"],
                    "title": task_row["title"],
                    "status": task_row["status"],
                }

            self._assign_task(agent, task_id)

            blockers = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                }
                for r in self._conn.execute(
                    """
                    MATCH (t:Task {id: $task_id})-[:DEPENDS_ON]->(dep:Task)
                    WHERE dep.status <> 'done'
                    RETURN dep.id AS id, dep.title AS title, dep.status AS status
                    ORDER BY dep.id ASC
                    """,
                    {"task_id": task_id},
                ).fetchall()
            ]

            self._record_event(
                "task",
                agent=agent,
                summary=f"{agent} took {task_row['id']}: {task_row['title']}",
                details={
                    "action": "take",
                    "task_id": task_row["id"],
                    "title": task_row["title"],
                    "blockers": [b["id"] for b in blockers],
                },
            )

            return {
                "ok": True,
                "agent": agent,
                "task": {
                    "id": task_row["id"],
                    "title": task_row["title"],
                    "status": "in_progress",
                    "created_at": task_row["created_at"],
                },
                "blockers": blockers,
            }

    def _next_candidate(
        self, agent: str, hints: list[str], lost: set[str], now: str,
    ) -> dict[str, Any]:
        tasks = self._conn.execute(
            """
            MATCH (t:Task {status: 'in_progress'})-[:ASSIGNED_TO]->(:Agent {name: $agent})
            WITH t ORDER BY t.created_at, t.id LIMIT 1
            OPTIONAL MATCH (t)-[:TOUCHES]->(f:File)
            RETURN t.id AS id, t.title AS title, t.created_at AS created_at,
                   collect(DISTINCT f.path) AS files
            """,
            {"agent": agent},
        ).fetchall()
        resumed = bool(tasks)
        if not resumed:
            tasks = self._conn.execute(
                """
                MATCH (t:Task {status: 'todo'})
                OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(owner:Agent)
                WITH t, owner WHERE owner IS NULL OR owner.name = $agent
                OPTIONAL MATCH (t)-[:TOUCHES]->(f:File)
                RETURN t.id AS id, t.title AS title, t.created_at AS created_at,
                       t.reclaimed_from AS reclaimed_from, t.idle_seconds AS idle_seconds,
                       collect(DISTINCT f.path) AS files
                ORDER BY id
                """,
                {"agent": agent},
            ).fetchall()
        dependencies: dict[str, dict[str, str]] = defaultdict(dict)
        dependents: dict[str, list[str]] = defaultdict(list)
        for edge in self._conn.execute(
            """
            MATCH (t:Task)-[:DEPENDS_ON]->(p:Task)
            RETURN t.id AS task, p.id AS prereq, p.status AS status
            """
        ).fetchall():
            dependencies[edge["task"]][edge["prereq"]] = edge["status"]
            dependents[edge["prereq"]].append(edge["task"])

        held = {
            row["path"]: row["holder"]
            for row in self._conn.execute(
                """
                MATCH (a:Agent)-[r:CLAIMS]->(f:File)
                WHERE r.expires_at > $now AND a.name <> $agent
                RETURN f.path AS path, a.name AS holder
                """,
                {"agent": agent, "now": now},
            ).fetchall()
        }
        skipped = []
        best = None
        best_paths: list[str] = []
        best_downstream: list[str] = []
        for row in tasks:
            task_id = row["id"]
            deps = dependencies[task_id]
            waiting = sorted(dep for dep, status in deps.items() if status != "done")
            if waiting and not resumed:
                skipped.append({"id": task_id, "why": f"waiting on {', '.join(waiting)}"})
                continue

            paths = set(hints)
            invalid = []
            for path in filter(None, row["files"] or []):
                try:
                    paths.add(_file_path(path))
                except ValueError as exc:  # A legacy task can declare an out-of-repo path.
                    invalid.append(str(exc))
            if invalid and not resumed:
                skipped.append({"id": task_id, "why": invalid[0]})
                continue
            ordered_paths = sorted(paths)
            busy = [path for path in self._stored_paths(ordered_paths) if path in held]
            conflicts = invalid + [
                f"files claimed by {held[path]}: {_file_path(path)}"
                for path in busy
            ]
            if conflicts or (not resumed and task_id in lost):
                skipped.append({"id": task_id, "why": "; ".join(conflicts) or "concurrent update"})
                if not resumed:
                    continue
                busy_paths = {_file_path(path) for path in busy}
                ordered_paths = [path for path in ordered_paths if path not in busy_paths]

            unblocks = _downstream(task_id, dependents)
            # Rows are in id order, so an equally ranked task keeps its place.
            if best is None or len(unblocks) > len(best_downstream):
                best, best_paths, best_downstream = row, ordered_paths, unblocks

        if best is None:
            return {
                "task": None, "resumed": False,
                "reason": f"No ready task is available for {agent}.", "skipped": skipped,
            }

        task_id = best["id"]
        reclaim = {}
        if resumed:
            reason = f"Resuming {task_id} assigned to you."
        else:
            if best["reclaimed_from"] is not None:
                reclaim = {"reclaimed_from": best["reclaimed_from"], "idle_seconds": best["idle_seconds"]}
            deps = dependencies[task_id]
            prerequisites = f" ({', '.join(sorted(deps))} done)" if deps else ""
            impact = f" and unblocks {', '.join(best_downstream)}" if best_downstream else ""
            availability = "all required files are available" if best_paths else "no files are required"
            reason = f"{task_id} is ready{prerequisites}{impact} ({availability})."
        return {
            "task": {
                "id": task_id,
                "title": best["title"],
                "status": "in_progress",
                "created_at": best["created_at"],
                "assigned_to": agent,
            },
            **reclaim,
            "claimed_files": best_paths,
            "resumed": resumed,
            "unblocks": best_downstream,
            "reason": reason,
            "skipped": skipped,
        }

    def take_next(
        self, agent: str, *, files_hint: list[str] | None = None,
    ) -> dict[str, Any]:
        """Resume assigned work or take the ready task with the most downstream dependents.

        files_hint supplies additional files the agent needs along with the task's declarations.
        """
        hints = _file_paths(files_hint or [])
        lost: set[str] = set()
        while True:
            task_id = None
            try:
                with self._tx(write=True):
                    now = self._clock()
                    since = fmt_ts(now)
                    self._touch_agent(agent, since)
                    self._reclaim_stale(now)
                    result = self._next_candidate(agent, hints, lost, since)
                    if result["task"] is not None:
                        task_id = result["task"]["id"]
                        if not result["resumed"]:
                            self._assign_task(agent, task_id)
                        if paths := result["claimed_files"]:
                            expires = fmt_ts(now + timedelta(minutes=DEFAULT_CLAIM_MINUTES))
                            self._write_claims(agent, task_id, paths, since, expires)
                            result.update(self._co_change_hints(paths))
                            result["warnings"] = codegraph.dependency_warnings(self._conn, agent, paths, since)
                    self._record_event(
                        "take_next", agent=agent, summary=result["reason"],
                        details={"task_id": task_id, "paths": result.get("claimed_files", [])},
                        ts=since,
                    )
                    return result
            except relate.Error as exc:
                # A failed statement or commit requires a rollback and a fresh snapshot.
                claim_race = isinstance(exc, relate.IntegrityError) and "claim_file_unique" in str(exc)
                write_race = exc.neo4j_code == "Neo.TransientError.Transaction.Outdated"
                if task_id is None or not (claim_race or write_race):
                    raise
                lost.add(task_id)

    def _write_claims(
        self,
        agent: str,
        task_id: str | None,
        unique_paths: list[str],
        now_iso: str,
        expires_iso: str,
    ) -> None:
        """Create or renew the checked paths within the caller's transaction."""
        # Treat expired claims as free by purging them before claim creation.
        self._conn.execute(
            """
            MATCH ()-[r:CLAIMS]->(:File)
            WHERE r.expires_at <= $now
            DELETE r
            """,
            {"now": now_iso},
        )

        aliases = [alias for path in unique_paths for alias in self._path_aliases.get(path, ())]
        if aliases:
            self._conn.execute(
                "MATCH (:Agent {name: $agent})-[c:CLAIMS]->(f:File) "
                "WHERE f.path IN $aliases DELETE c",
                {"agent": agent, "aliases": aliases},
            )

        self._conn.execute(
            """
            MATCH (a:Agent {name: $agent})
            UNWIND $paths AS path
            MERGE (f:File {path: path})
            MERGE (a)-[r:CLAIMS]->(f)
            SET r.since = $since, r.expires_at = $expires_at,
                r.task_id = $task_id, r.file_path = path
            """,
            {
                "agent": agent,
                "paths": unique_paths,
                "since": now_iso,
                "expires_at": expires_iso,
                "task_id": task_id,
            },
        )
        if task_id is not None:
            self._conn.execute(
                """
                MATCH (t:Task {id: $task_id})
                UNWIND $paths AS path
                MATCH (f:File {path: path})
                MERGE (t)-[:TOUCHES]->(f)
                """,
                {"task_id": task_id, "paths": unique_paths},
            )

    def claim_files(
        self,
        agent: str,
        paths: list[str],
        task_id: str | None = None,
        ttl_minutes: float = DEFAULT_CLAIM_MINUTES,
    ) -> dict[str, Any]:
        """Atomically claim files for an agent, or return a conflict with alternatives."""
        self.heartbeat(agent)
        unique_paths = _file_paths(paths)
        now_dt = self._clock()
        now_iso = fmt_ts(now_dt)
        expires_iso = fmt_ts(now_dt + timedelta(minutes=ttl_minutes))

        with self._tx(write=True):
            if task_id is not None:
                task = self._conn.execute(
                    "MATCH (t:Task {id: $id}) RETURN t.id AS id",
                    {"id": task_id},
                ).fetchall()
                if not task:
                    return {
                        "granted": False,
                        "conflict": False,
                        "warnings": [],
                        "reason": "task_not_found",
                        "task_id": task_id,
                        "agent": agent,
                    }

            if not unique_paths:
                return {
                    "granted": True,
                    "conflict": False,
                    "agent": agent,
                    "paths": [],
                    "warnings": [],
                    "task_id": task_id,
                    "since": now_iso,
                    "expires_at": expires_iso,
                }

            conflict_rows = self._conn.execute(
                """
                MATCH (holder:Agent)-[r:CLAIMS]->(f:File)
                WHERE f.path IN $paths AND holder.name <> $agent AND r.expires_at > $now
                OPTIONAL MATCH (t:Task {id: r.task_id})
                RETURN f.path AS path, holder.name AS holder, r.task_id AS task_id,
                       t.title AS task_title, r.since AS since, r.expires_at AS expires_at
                ORDER BY f.path ASC
                """,
                {"paths": self._stored_paths(unique_paths), "agent": agent, "now": now_iso},
            ).fetchall()

            warnings = codegraph.dependency_warnings(self._conn, agent, unique_paths, now_iso)
            if conflict_rows:
                conflicts = [
                    {
                        "path": _file_path(r["path"]),
                        "holder": r["holder"],
                        "task_id": r["task_id"],
                        "task_title": r["task_title"],
                        "since": r["since"],
                        "expires_at": r["expires_at"],
                    }
                    for r in conflict_rows
                ]
                alt_rows = self._conn.execute(
                    """
                    MATCH (t:Task)
                    WHERE t.status <> 'done'
                      AND NOT EXISTS { MATCH (t)-[:ASSIGNED_TO]->(:Agent) }
                      AND NOT EXISTS {
                          MATCH (t)-[:DEPENDS_ON]->(dep:Task)
                          WHERE dep.status <> 'done'
                      }
                      AND NOT EXISTS {
                          MATCH (t)-[:TOUCHES]->(cf:File)<-[cr:CLAIMS]-(other:Agent)
                          WHERE other.name <> $agent AND cr.expires_at > $now
                      }
                    OPTIONAL MATCH (t)-[:TOUCHES]->(f:File)
                    WITH t, collect(DISTINCT f.path) AS files
                    RETURN t.id AS id, t.title AS title, t.status AS status, files
                    ORDER BY t.created_at ASC, t.id ASC
                    LIMIT 3
                    """,
                    {"agent": agent, "now": now_iso},
                ).fetchall()
                alternatives = [
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "status": r["status"],
                        "touches": _clean_list(r["files"]),
                    }
                    for r in alt_rows
                ]
                conflict_paths = [c["path"] for c in conflicts]
                self._record_event(
                    "conflict",
                    agent=agent,
                    summary=(
                        f"{agent} claim conflict on {', '.join(conflict_paths)} "
                        f"(held by {conflicts[0]['holder']}"
                        + (f" on {conflicts[0]['task_id']}" if conflicts[0].get("task_id") else "")
                        + ")"
                    ),
                    details={
                        "paths": conflict_paths,
                        "holder": conflicts[0]["holder"],
                        "task_id": conflicts[0]["task_id"],
                        "task_title": conflicts[0]["task_title"],
                        "conflicts": conflicts,
                        "alternatives": [
                            {"id": a["id"], "title": a["title"]} for a in alternatives
                        ],
                    },
                    ts=now_iso,
                )
                return {
                    "granted": False,
                    "conflict": True,
                    "warnings": warnings,
                    "agent": agent,
                    "holder": conflicts[0]["holder"],
                    "task_id": conflicts[0]["task_id"],
                    "task_title": conflicts[0]["task_title"],
                    "conflicts": conflicts,
                    "alternatives": alternatives,
                }

            self._write_claims(agent, task_id, unique_paths, now_iso, expires_iso)

            self._record_event(
                "claim",
                agent=agent,
                summary=(
                    f"{agent} claimed {', '.join(unique_paths)}"
                    + (f" for {task_id}" if task_id else "")
                ),
                details={
                    "paths": unique_paths,
                    "task_id": task_id,
                    "expires_at": expires_iso,
                },
                ts=now_iso,
            )

            return {
                "granted": True,
                "conflict": False,
                "agent": agent,
                "paths": unique_paths,
                "task_id": task_id,
                "since": now_iso,
                "expires_at": expires_iso,
                "warnings": warnings,
                **self._co_change_hints(unique_paths),
            }

    def index_code(self, paths: list[str] | None = None, *, repo: str | Path = ".") -> dict[str, Any]:
        """Index tracked source blobs from the Git index, optionally for specific paths."""
        from agentboard.hooks import resolve_git_root

        root = resolve_git_root(Path(repo))
        with self._tx():
            return codegraph.index(self._conn, root, _file_paths(paths) if paths is not None else None)

    def code_index_empty(self) -> bool:
        with self._tx(write=False):
            return not self._conn.execute("MATCH (f:File) WHERE f.sha IS NOT NULL RETURN f.path LIMIT 1").fetchall()

    def code_index_needs_refresh(self) -> bool:
        with self._tx(write=False):
            counts = self._conn.execute("""
                MATCH (f:File) WHERE f.sha IS NOT NULL
                RETURN count(f) AS indexed,
                       count(CASE WHEN f.index_version = $version THEN f.parser END) AS current
            """, {"version": codegraph.INDEX_VERSION}).fetchone()
            return not counts["indexed"] or counts["indexed"] != counts["current"]

    def _claims_on_paths(self, paths, now):
        return self._conn.execute("""
            MATCH (a:Agent)-[c:CLAIMS]->(f:File)
            WHERE f.path IN $paths AND c.expires_at > $now
            RETURN f.path AS path, a.name AS agent, c.task_id AS task_id ORDER BY path, agent
        """, {"paths": paths, "now": now}).data()

    def code_path(self, source: str, target: str, max_hops: int = 6) -> dict[str, Any]:
        """Return all shortest directed code paths within the bound and active claims on their files."""
        source, target = _file_path(source), _file_path(target)
        with self._tx(write=False):
            result = codegraph.shortest_paths(self._conn, source, target, max_hops)
            files = sorted({node["path"] for route in result["paths"] for node in route["nodes"]})
            claims = self._claims_on_paths(self._stored_paths(files), fmt_ts(self._clock())) if files else []
            return {"source": source, "target": target, "max_hops": max_hops, **result, "claims": claims}

    def impact(self, path_or_symbol: str, agent: str | None = None, min_confidence: str = "INFERRED") -> dict[str, Any]:
        """Find importers/callers within three hops and their live work and decisions."""
        if agent is not None and not self.read_only:
            self.heartbeat(agent)
        return self.inspect_impact(path_or_symbol, agent, min_confidence)

    def inspect_impact(self, path_or_symbol: str, agent: str | None = None, min_confidence: str = "INFERRED") -> dict[str, Any]:
        """Inspect impact using an optional owner filter, including from a dashboard."""
        target = _file_path(path_or_symbol)
        with self._tx(write=False):
            result = {"target": target, **codegraph.dependents(self._conn, target, min_confidence)}
            result["decisions_on_dependents"] = []
            if result["status"] != "ok":
                return result
            hits = result["dependents"]
            if hits:
                neighbors = self._decisions_via_code(
                    result["path"], 3, dependents_only=True, min_confidence=min_confidence,
                    symbol=None if target == result["path"] else result["symbols"][0],
                )
                result["decisions_on_dependents"] = [d for d in neighbors if d["active"]][:3]
            paths = self._stored_paths(sorted({result["path"], *(h["path"] for h in hits)}))
            symbols = result["symbols"] + [h["id"] for h in hits if h["kind"] == "symbol"]
            params = {"paths": paths, "symbols": symbols, "now": fmt_ts(self._clock())}
            result["claims"] = self._claims_on_paths(paths, params["now"])
            result["tasks"] = self._conn.execute("""
                MATCH (a:Agent)<-[:ASSIGNED_TO]-(t:Task)-[:TOUCHES]->(f:File)
                WHERE f.path IN $paths AND t.status = 'in_progress'
                RETURN f.path AS path, a.name AS agent, t.id AS task_id ORDER BY path, task_id
            """, params).data()
            result["decisions"] = self._conn.execute("""
                MATCH (d:Decision)-[:ABOUT]->(n)
                WHERE (n:File AND n.path IN $paths) OR (n:Symbol AND n.id IN $symbols)
                   OR (n:Task AND EXISTS { MATCH (n)-[:TOUCHES]->(f:File) WHERE f.path IN $paths })
                RETURN DISTINCT d.id AS id, d.summary AS summary,
                       coalesce(n.id, n.path) AS about ORDER BY id, about
            """, params).data()
            if agent is None:
                target_claims = {r["agent"] for r in result["claims"] if _file_path(r["path"]) == result["path"]}
                if len(target_claims) == 1:
                    agent = target_claims.pop()
            if agent is not None:
                for key in ("claims", "tasks"):
                    result[key] = [r for r in result[key] if r["agent"] != agent]
            result["excluded_agent"] = agent
            return result

    def co_changes(
        self, path: str | None = None, limit: int = 10, min_shared: int = 2,
    ) -> list[dict[str, Any]]:
        """Rank partners by shared commits, then by the fraction of path's commits.

        Without a path, show each pair once, with the alphabetically first path
        as the denominator. Include solo commits in that denominator.
        """
        paths = [_file_path(path)] if path is not None else []
        with self._tx(write=False):
            return self._co_changes_in_tx(paths, limit, min_shared)

    def _co_changes_in_tx(
        self, paths: list[str], limit: int, min_shared: int,
    ) -> list[dict[str, Any]]:
        scope = "WHERE f.path IN $stored_paths" if paths else ""
        pair_filter = "NOT (partner IN $paths)" if paths else "path < partner"
        aliases = {raw: canonical for canonical, raws in self._path_aliases.items() for raw in raws}
        rows = self._conn.execute(
            f"""
            MATCH (f:File) {scope}
            MATCH (f)<-[:TOUCHES]-(touch:Commit)
            WITH coalesce($aliases[f.path], f.path) AS path,
                 collect(DISTINCT f) AS nodes, count(DISTINCT touch.sha) AS total
            UNWIND nodes AS f
            MATCH (f)<-[:TOUCHES]-(c:Commit)-[:TOUCHES]->(g:File)
            WITH path, total, coalesce($aliases[g.path], g.path) AS partner, c.sha AS sha
            WHERE {pair_filter}
            WITH DISTINCT path, total, partner, sha ORDER BY sha
            WITH path, total, partner, count(*) AS shared, collect(sha)[0..2] AS examples
            WHERE shared >= $minimum
            RETURN path, partner, shared, total, toFloat(shared) / total AS ratio, examples
            ORDER BY shared DESC, ratio DESC, path, partner LIMIT $limit
            """,
            {"paths": paths, "stored_paths": self._stored_paths(paths), "aliases": aliases,
             "minimum": min_shared, "limit": max(0, limit)},
        ).data()
        for row in rows:
            row["examples"] = [sha[:7] for sha in row["examples"]]
        return rows

    def _co_change_hints(self, paths: list[str]) -> dict[str, Any]:
        hints = [
            f"{r['path']} often changes with: {r['partner']} ({r['shared']}/{r['total']} commits)"
            for r in self._co_changes_in_tx(paths, limit=3, min_shared=2)
        ]
        return {"hints": hints} if hints else {}

    def declare_interface(
        self, agent: str, task_id: str, interface: str,
        provides: list[str] | None = None, requires: list[str] | None = None,
    ) -> dict[str, Any]:
        """Replace each supplied role's fields and report current and resolved conflicts."""
        self.heartbeat(agent)
        if not agent.strip() or not interface.strip():
            raise ValueError("Agent and interface names must be non-empty")
        if provides is None and requires is None:
            raise ValueError("Supply provides or requires for the task")
        declarations = {}
        for role, fields in (("PROVIDES", provides), ("REQUIRES", requires)):
            if fields is not None:
                if not isinstance(fields, list) or not all(isinstance(f, str) and f.strip() for f in fields):
                    raise ValueError(f"{role} fields must be a list of non-empty strings")
                declarations[role] = _dedupe_preserve_order(fields)

        with self._tx(write=True):
            task = self._conn.execute(
                "MATCH (t:Task {id: $id}) RETURN t.id", {"id": task_id},
            ).fetchone()
            if not task:
                return {"ok": False, "reason": "task_not_found", "task_id": task_id}
            before = self._contract_conflicts_in_tx(interface)
            at = fmt_ts(self._clock())
            for role, fields in declarations.items():
                self._conn.execute(
                    f"""
                    MATCH (t:Task {{id: $task_id}})
                    MERGE (i:Interface {{name: $interface}})
                    MERGE (t)-[r:{role}]->(i)
                    SET r.fields = $fields, r.agent = $agent, r.at = $at
                    """,
                    {"task_id": task_id, "interface": interface, "fields": fields, "agent": agent, "at": at},
                )
            conflicts = self._contract_conflicts_in_tx(interface)
            open_issues = {(c["consumer_task"], c["status"]) for c in conflicts}
            resolved = [c for c in before if (c["consumer_task"], c["status"]) not in open_issues]
            details = {
                "interface": interface, "task_id": task_id,
                **{role.lower(): fields for role, fields in declarations.items()},
                "conflicts": conflicts, "resolved_conflicts": resolved,
            }
            self._record_event(
                "contract", agent=agent, ts=at, details=details,
                summary=f"{task_id} updated {interface} ({len(conflicts)} open conflicts)",
            )
            return {"ok": True, **details}

    def contract_conflicts(self, interface: str | None = None) -> list[dict[str, Any]]:
        """Return unsatisfied consumer requirements across the board or for one interface."""
        with self._tx(write=False):
            return self._contract_conflicts_in_tx(interface)

    def _contract_conflicts_in_tx(self, interface: str | None = None) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            MATCH (c:Task)-[r:REQUIRES]->(i:Interface)
            WHERE $interface IS NULL OR i.name = $interface
            OPTIONAL MATCH (i)<-[d:PROVIDES]-(p:Task)
            RETURN i.name AS interface, c.id AS consumer_task, r.agent AS consumer_agent,
                   r.fields AS required, collect(CASE WHEN p IS NOT NULL THEN
                       {task: p.id, agent: d.agent, fields: d.fields} END) AS providers
            ORDER BY interface, consumer_task
            """,
            {"interface": interface},
        ).fetchall()
        conflicts = []
        for row in rows:
            providers = sorted(row["providers"], key=lambda p: p["task"])
            available = {field for p in providers for field in p["fields"]}
            missing = sorted(set(row["required"]) - available)
            if providers and not missing:
                continue
            provider_tasks = [p["task"] for p in providers]
            conflicts.append({
                "interface": row["interface"],
                "consumer_task": row["consumer_task"], "consumer_agent": row["consumer_agent"],
                "provider_tasks": provider_tasks, "provider_agents": [p["agent"] for p in providers],
                "status": "mismatch" if providers else "no_provider", "missing": missing,
                "path": [row["consumer_task"], row["interface"], *provider_tasks[:1]],
            })
        return conflicts

    def release(
        self,
        agent: str,
        paths: list[str] | str | None = "all",
    ) -> dict[str, Any]:
        """Release specific claimed file paths or all claims held by an agent."""
        self.heartbeat(agent)
        with self._tx(write=True):
            if paths is None or paths == "all":
                rows = self._conn.execute(
                    """
                    MATCH (a:Agent {name: $agent})-[r:CLAIMS]->(f:File)
                    WITH r, f.path AS path
                    DELETE r
                    RETURN path
                    ORDER BY path ASC
                    """,
                    {"agent": agent},
                ).fetchall()
            else:
                path_list = [paths] if isinstance(paths, str) else list(paths)
                rows = self._conn.execute(
                    """
                    MATCH (a:Agent {name: $agent})-[r:CLAIMS]->(f:File)
                    WHERE f.path IN $paths
                    WITH r, f.path AS path
                    DELETE r
                    RETURN path
                    ORDER BY path ASC
                    """,
                    {"agent": agent, "paths": self._stored_paths(_file_paths(path_list))},
                ).fetchall()

            released_paths = [r["path"] for r in rows]
            if released_paths:
                self._record_event(
                    "release",
                    agent=agent,
                    summary=f"{agent} released {', '.join(released_paths)}",
                    details={"paths": released_paths},
                )

            return {
                "agent": agent,
                "released": released_paths,
            }

    def log_decision(
        self,
        agent: str,
        summary: str,
        rationale: str,
        about_paths: list[str] | None = None,
        about_task: str | None = None,
        supersedes: str | None = None,
        decision_id: str | None = None,
        about_symbols: list[str] | None = None,
        about_commit: str | None = None,
    ) -> dict[str, Any]:
        """Record a design/implementation decision linked to files, tasks, and prior decisions."""
        self.heartbeat(agent)
        if not summary or not summary.strip():
            raise ValueError("Decision summary must be non-empty")
        dec_id = decision_id or f"D-{uuid.uuid4().hex[:8]}"
        now_iso = fmt_ts(self._clock())
        paths = _file_paths(about_paths or [])
        dim = int(self._embedder.dimensions)
        embedding = self._embedder.embed(decision_embedding_text(summary, rationale))

        with self._tx(write=True):
            self._conn.execute(
                f"""
                MERGE (a:Agent {{name: $agent}})
                CREATE (d:Decision {{
                    id: $id,
                    summary: $summary,
                    rationale: $rationale,
                    created_at: $created_at,
                    embedding: vector($embedding, {dim}, FLOAT32)
                }})
                CREATE (a)-[:DECIDED]->(d)
                """,
                {
                    "agent": agent,
                    "id": dec_id,
                    "summary": summary,
                    "rationale": rationale,
                    "created_at": now_iso,
                    "embedding": embedding,
                },
            )

            if paths:
                self._conn.execute(
                    """
                    MATCH (d:Decision {id: $id})
                    UNWIND $paths AS path
                    MERGE (f:File {path: path})
                    MERGE (d)-[:ABOUT]->(f)
                    """,
                    {"id": dec_id, "paths": paths},
                )

            symbol_ids = []
            unresolved_symbols = []
            for target in dict.fromkeys(about_symbols or []):
                matches = codegraph.resolve_symbol(self._conn, target)
                if len(matches) != 1:
                    # The code may not be committed/indexed yet, or the name is
                    # ambiguous. Keep the decision and report the symbol.
                    unresolved_symbols.append({"symbol": target, "matches": len(matches)})
                    continue
                symbol_ids.append(matches[0]["id"])
            if symbol_ids:
                self._conn.execute("""
                    MATCH (d:Decision {id: $id}), (s:Symbol) WHERE s.id IN $symbols
                    MERGE (d)-[:ABOUT]->(s)
                """, {"id": dec_id, "symbols": symbol_ids})

            if about_commit is not None:
                linked = self._conn.execute("""
                    MATCH (d:Decision {id:$id}), (c:Commit {sha:$sha})
                    MERGE (d)-[:DOCUMENTS]->(c) RETURN c.sha AS sha
                """, {"id": dec_id, "sha": about_commit}).fetchone()
                if not linked:
                    raise ValueError(f"Commit not found: {about_commit}")

            if about_task is not None:
                task_rows = self._conn.execute(
                    """
                    MATCH (d:Decision {id: $id}), (t:Task {id: $task_id})
                    MERGE (d)-[:ABOUT]->(t)
                    RETURN t.id AS task_id
                    """,
                    {"id": dec_id, "task_id": about_task},
                ).fetchall()
                if not task_rows:
                    raise ValueError(f"Task not found: {about_task}")

            if supersedes is not None:
                sup_rows = self._conn.execute(
                    """
                    MATCH (d:Decision {id: $id}), (old:Decision {id: $old_id})
                    MERGE (d)-[:SUPERSEDES]->(old)
                    RETURN old.id AS old_id
                    """,
                    {"id": dec_id, "old_id": supersedes},
                ).fetchall()
                if not sup_rows:
                    raise ValueError(f"Superseded decision not found: {supersedes}")

            sup_note = f" (supersedes {supersedes})" if supersedes else ""
            self._record_event(
                "decision",
                agent=agent,
                summary=f"{agent} logged {dec_id}{sup_note}: {summary}",
                details={
                    "decision_id": dec_id,
                    "summary": summary,
                    "about_paths": paths,
                    "about_symbols": symbol_ids,
                    "about_commit": about_commit,
                    "about_task": about_task,
                    "supersedes": supersedes,
                },
                ts=now_iso,
            )

        return {
            "id": dec_id,
            "about_symbols": symbol_ids,
            "about_commit": about_commit,
            "unresolved_symbols": unresolved_symbols,
            "agent": agent,
            "summary": summary,
            "rationale": rationale,
            "created_at": now_iso,
            "about_paths": paths,
            "about_task": about_task,
            "supersedes": supersedes,
        }

    def _decisions_via_code(
        self, path: str, depth: int, *, dependents_only: bool = False,
        min_confidence: str | None = None, symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        """Find one shortest directed import or call receipt per decision in the read transaction."""
        seeds = ("MATCH (root:Symbol {id: $symbol})" if symbol else
                 "MATCH (root) WHERE (root:File OR root:Symbol) AND root.path IN $paths")
        edges = f"[:IMPORTS|CALLS*1..{depth}]"
        walks = [f"WITH root MATCH p=(root)<-{edges}-(hit) RETURN p, hit, 'dependent' AS direction"]
        if not dependents_only:
            walks.append(f"WITH root MATCH p=(root)-{edges}->(hit) RETURN p, hit, 'dependency' AS direction")

        # A call reaches a specific symbol and its owning file. Other symbols in
        # that file may have unrelated decisions and need their own call receipt.
        allowed = None
        if min_confidence is not None:
            allowed = list(codegraph.CONFIDENCE[codegraph.CONFIDENCE.index(min_confidence):])
        rows = self._conn.execute(f"""
            {seeds}
            CALL {{ {' UNION ALL '.join(walks)} }}
            WITH root, p, hit, direction
            WHERE hit <> root AND ($symbol IS NOT NULL OR NOT hit.path IN $paths)
              AND ($allowed IS NULL OR all(r IN relationships(p) WHERE r.confidence IN $allowed))
            CALL {{
                WITH hit RETURN hit AS subject
                UNION ALL
                WITH hit
                UNWIND [hit.path] + coalesce($aliases[hit.path], []) AS stored_path
                MATCH (subject:File {{path: stored_path}})
                WHERE subject <> hit AND NOT stored_path IN $paths
                RETURN subject
            }}
            MATCH (subject)<-[:ABOUT]-(d:Decision)
            RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale,
                   hit.path AS file, coalesce(subject.id, subject.path) AS about,
                   length(p) AS hops, direction,
                   [r IN relationships(p) | {{source: coalesce(startNode(r).id, startNode(r).path),
                       target: coalesce(endNode(r).id, endNode(r).path), type: type(r),
                       confidence: r.confidence, via: r.via}}] AS route,
                   [(d)-[:SUPERSEDES]->(old:Decision) | old.id] AS supersedes,
                   [(newer:Decision)-[:SUPERSEDES]->(d) | newer.id] AS superseded_by
            ORDER BY hops, id, (subject = hit) DESC, file, about, direction,
                     [n IN nodes(p) | coalesce(n.id, n.path)]
        """, {"paths": self._stored_paths([path]), "symbol": symbol,
              "aliases": dict(self._path_aliases), "allowed": allowed})
        decisions = {}
        for row in rows.data():
            if row["id"] not in decisions:
                row["supersedes"] = sorted(row["supersedes"])
                row["superseded_by"] = sorted(row["superseded_by"])
                row["active"] = not row["superseded_by"]
                decisions[row["id"]] = row
        return list(decisions.values())

    def why(self, path: str, depth: int = 0) -> dict[str, Any]:
        """Read a file's history and optionally follow imports and calls to neighboring decisions."""
        if type(depth) is not int or not 0 <= depth <= 3:
            raise ValueError("depth must be an integer between 0 and 3")
        path = _file_path(path)
        stored_paths = self._stored_paths([path])
        now_iso = fmt_ts(self._clock())
        with self._tx(write=False):
            dec_rows = self._conn.execute(
                """
                CALL {
                    MATCH (d:Decision)-[:ABOUT]->(n)
                    WHERE (n:File OR n:Symbol) AND n.path IN $paths RETURN d
                    UNION
                    MATCH (d:Decision)-[:DOCUMENTS]->(:Commit)-[:TOUCHES]->(f:File)
                    WHERE f.path IN $paths RETURN d
                }
                MATCH (a:Agent)-[:DECIDED]->(d)
                WITH DISTINCT a, d
                OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
                OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
                RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale,
                       d.created_at AS created_at, a.name AS agent,
                       collect(DISTINCT older.id) AS supersedes,
                       collect(DISTINCT newer.id) AS superseded_by
                ORDER BY d.created_at ASC, d.id ASC
                """,
                {"paths": stored_paths},
            ).fetchall()

            decisions = []
            for r in dec_rows:
                superseded_by = sorted(_clean_list(r["superseded_by"]))
                decisions.append(
                    {
                        "id": r["id"],
                        "summary": r["summary"],
                        "rationale": r["rationale"],
                        "created_at": r["created_at"],
                        "agent": r["agent"],
                        "supersedes": sorted(_clean_list(r["supersedes"])),
                        "superseded_by": superseded_by,
                        "active": len(superseded_by) == 0,
                    }
                )

            commit_rows = self._conn.execute(
                """
                MATCH (c:Commit)-[:TOUCHES]->(f:File)
                WHERE f.path IN $paths
                WITH DISTINCT c
                OPTIONAL MATCH (t:Task)-[:PRODUCED]->(c)
                OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(a:Agent)
                RETURN c.sha AS sha, c.message AS message, c.created_at AS created_at,
                       coalesce(c.source, 'agent') AS source, t.id AS task_id, t.title AS task_title, a.name AS agent
                ORDER BY c.created_at ASC, c.sha ASC
                """,
                {"paths": stored_paths},
            ).fetchall()

            commits = [
                {
                    "sha": r["sha"],
                    "source": r["source"],
                    "message": r["message"],
                    "created_at": r["created_at"],
                    "task_id": r["task_id"],
                    "task_title": r["task_title"],
                    "agent": r["agent"],
                }
                for r in commit_rows
            ]

            claim_rows = self._conn.execute(
                """
                MATCH (a:Agent)-[r:CLAIMS]->(f:File)
                WHERE f.path IN $paths AND r.expires_at > $now
                OPTIONAL MATCH (t:Task {id: r.task_id})
                RETURN a.name AS holder, r.task_id AS task_id, t.title AS task_title,
                       r.since AS since, r.expires_at AS expires_at
                """,
                {"paths": stored_paths, "now": now_iso},
            ).fetchall()

            current_claim = (
                {
                    "holder": claim_rows[0]["holder"],
                    "task_id": claim_rows[0]["task_id"],
                    "task_title": claim_rows[0]["task_title"],
                    "since": claim_rows[0]["since"],
                    "expires_at": claim_rows[0]["expires_at"],
                }
                if claim_rows
                else None
            )

            task_rows = self._conn.execute(
                """
                MATCH (t:Task)-[:TOUCHES]->(f:File)
                WHERE f.path IN $paths
                WITH DISTINCT t
                OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(a:Agent)
                RETURN t.id AS id, t.title AS title, t.status AS status, a.name AS assigned_to
                ORDER BY t.created_at ASC, t.id ASC
                """,
                {"paths": stored_paths},
            ).fetchall()

            tasks = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                    "assigned_to": r["assigned_to"],
                }
                for r in task_rows
            ]

            task_ids = {t["id"] for t in tasks}
            contract_conflicts = [
                c for c in self._contract_conflicts_in_tx()
                if c["consumer_task"] in task_ids or task_ids.intersection(c["provider_tasks"])
            ] if task_ids else []

            direct_ids = {d["id"] for d in decisions}
            query_parts = [path.replace("/", " ").replace("_", " ").replace(".", " ")]
            for d in decisions:
                query_parts.append(decision_embedding_text(d["summary"], d["rationale"]))
            for t in tasks:
                query_parts.append(t["title"])
            for cm in commits:
                query_parts.append(cm["message"])
            query_vec = self._embedder.embed("\n".join(p for p in query_parts if p))

            _, candidates = self._recall_in_tx(
                path, query_vec, limit=max(10, len(direct_ids) + 6), ranker="graph"
            )
            related: list[dict[str, Any]] = []
            for item in candidates:
                if item["id"] in direct_ids:
                    continue
                if not item["about_paths"] or path in item["about_paths"]:
                    continue
                rel_entry = dict(item)
                rel_entry["label"] = "related"
                related.append(rel_entry)
                if len(related) >= 3:
                    break

            result = {
                "path": path,
                "decisions": decisions,
                "related": related,
                "commits": commits,
                "current_claim": current_claim,
                "co_changes": self._co_changes_in_tx([path], limit=3, min_shared=2),
                "tasks": tasks,
                "contract_conflicts": contract_conflicts,
            }

            if depth:
                neighbors = self._decisions_via_code(path, depth)
                result["related_decisions"] = [d for d in neighbors if d["active"]]
                result["superseded_related_decisions"] = [d for d in neighbors if not d["active"]]
            return result

    @staticmethod
    def _format_recall_row(row: Any) -> dict[str, Any]:
        superseded_by = sorted(_clean_list(row["superseded_by"]))
        raw_commits = [
            {
                "sha": cm["sha"],
                "message": cm["message"],
                "created_at": cm["created_at"],
            }
            for cm in _clean_list(row["raw_commits"])
            if isinstance(cm, dict) and cm.get("sha") is not None
        ]
        raw_commits.sort(key=lambda c: (c.get("created_at") or "", c["sha"]))
        return {
            "id": row["id"],
            "summary": row["summary"],
            "rationale": row["rationale"],
            "created_at": row["created_at"],
            "score": round(float(row["score"]), 4),
            "agent": row["agent"],
            "about_paths": sorted(_clean_list(row["about_paths"])),
            "about_tasks": sorted(_clean_list(row["about_tasks"])),
            "supersedes": sorted(_clean_list(row["supersedes"])),
            "superseded_by": superseded_by,
            "superseded": len(superseded_by) > 0,
            "active": len(superseded_by) == 0,
            "commits": raw_commits,
        }

    def _decision_vectors_in_tx(self, query_vec, limit):
        try:
            rows = self._conn.execute(f"""
                MATCH (d:Decision)
                SEARCH d IN (VECTOR INDEX {DECISION_VECTOR_INDEX} FOR $vec LIMIT $k) SCORE AS score
                RETURN d.id AS id, score ORDER BY score DESC, d.created_at DESC, id
            """, {"vec": query_vec, "k": limit}).fetchall()
            return "relate_vector_index", rows
        except relate.Error:
            # Read-only stores created before the vector index can still recall.
            rows = self._conn.execute("""
                MATCH (d:Decision)
                RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale,
                       d.embedding AS embedding, d.created_at AS created_at
            """).fetchall()
            scored = []
            for row in rows:
                embedding = row["embedding"]
                if embedding is None or len(embedding) != len(query_vec):
                    embedding = self._embedder.embed(decision_embedding_text(row["summary"] or "", row["rationale"] or ""))
                scored.append({"id": row["id"], "created_at": row["created_at"],
                               "score": cosine_similarity_01(query_vec, embedding)})
            scored.sort(key=lambda r: (-r["score"], r["created_at"] or "", r["id"]))
            return "python_cosine_fallback", scored[:limit]

    def _recall_in_tx(self, query, query_vec, limit, ranker):
        backend, vectors = self._decision_vectors_in_tx(
            query_vec, limit if ranker == "vector" else MAX_QUERY_LIMIT
        )
        if ranker == "vector":
            ranked = vectors
        else:
            ranked = decision_recall.rank(self._conn, query, vectors, impact=ranker == "graph")[:limit]
        results = self._conn.execute("""
            UNWIND $items AS item MATCH (d:Decision {id:item.id})
            OPTIONAL MATCH (a:Agent)-[:DECIDED]->(d)
            OPTIONAL MATCH (d)-[:ABOUT]->(s:Symbol)
            WITH d, item, a, collect(DISTINCT s.path) AS symbol_paths
            OPTIONAL MATCH (d)-[:DOCUMENTS]->(documented:Commit)
            OPTIONAL MATCH (documented)-[:TOUCHES]->(cf:File)
            WITH d, item, a, symbol_paths, collect(DISTINCT cf.path) AS commit_paths,
                 collect(DISTINCT CASE WHEN documented IS NOT NULL THEN
                     {sha:documented.sha, message:documented.message, created_at:documented.created_at}
                     ELSE NULL END) AS documented_commits
            OPTIONAL MATCH (d)-[:ABOUT]->(f:File)
            OPTIONAL MATCH (d)-[:ABOUT]->(t:Task)
            OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
            OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
            OPTIONAL MATCH (c:Commit)-[:TOUCHES]->(f)
            RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale, d.created_at AS created_at,
                   item.score AS score, item.position AS position, a.name AS agent,
                   collect(DISTINCT f.path) AS about_paths, symbol_paths, commit_paths, documented_commits,
                   collect(DISTINCT t.id) AS about_tasks,
                   collect(DISTINCT older.id) AS supersedes, collect(DISTINCT newer.id) AS superseded_by,
                   collect(DISTINCT CASE WHEN c IS NOT NULL
                        THEN {sha:c.sha, message:c.message, created_at:c.created_at} ELSE NULL END) AS raw_commits
            ORDER BY position
        """, {"items": [{"id": row["id"], "score": row["score"], "position": i}
                        for i, row in enumerate(ranked)]}).fetchall()
        formatted = []
        for row in results:
            item = self._format_recall_row(row)
            if ranker != "vector":
                paths = set(item["about_paths"])
                paths.update(_clean_list(row["symbol_paths"]))
                paths.update(_clean_list(row["commit_paths"]))
                item["about_paths"] = sorted(paths)
                commits = {c["sha"]: c for c in item["commits"] + _clean_list(row["documented_commits"])}
                item["commits"] = sorted(commits.values(), key=lambda c: (c["created_at"] or "", c["sha"]))
            formatted.append(item)
        return backend, formatted

    def recall_decisions(self, query: str, k: int = 5, *, ranker: str = "graph") -> dict[str, Any]:
        """Rank decisions by vector similarity and weighted code-graph evidence."""
        if ranker not in ("graph", "no_impact", "vector"):
            raise ValueError("Unknown decision ranker")
        if not query or not query.strip():
            raise ValueError("Query must be non-empty")
        limit = max(0, min(int(k), MAX_QUERY_LIMIT))
        if limit == 0:
            return {
                "query": query,
                "k": 0,
                "ranker": ranker,
                "backend": "relate_vector_index",
                "embedder": self._embedder.name,
                "results": [],
            }
        query_vec = self._embedder.embed(query)
        with self._tx(write=False):
            backend, results = self._recall_in_tx(query, query_vec, limit, ranker)
        return {
            "query": query,
            "k": limit,
            "ranker": ranker,
            "backend": backend,
            "embedder": self._embedder.name,
            "results": results,
        }

    def whats_blocking_me(self, agent: str) -> dict[str, Any]:
        """Traverse DEPENDS_ON*1..5 from an agent's open tasks to find deepest blockers."""
        if not self.read_only:
            self.heartbeat(agent)
        with self._tx(write=False):
            contract_conflicts = [
                c for c in self._contract_conflicts_in_tx()
                if agent == c["consumer_agent"] or agent in c["provider_agents"]
            ]
            rows = self._conn.execute(
                """
                MATCH (t:Task)-[:ASSIGNED_TO]->(:Agent {name: $agent})
                WHERE t.status <> 'done'
                MATCH p = (t)-[:DEPENDS_ON*1..5]->(b:Task)
                WHERE b.status <> 'done'
                OPTIONAL MATCH (b)-[:ASSIGNED_TO]->(owner:Agent)
                WITH t, b, owner, max(length(p)) AS depth,
                     NOT EXISTS {
                         MATCH (b)-[:DEPENDS_ON]->(deeper:Task)
                         WHERE deeper.status <> 'done'
                     } AS is_leaf
                RETURN t.id AS blocked_task_id, t.title AS blocked_task_title,
                       b.id AS blocker_id, b.title AS blocker_title,
                       b.status AS blocker_status, owner.name AS assigned_to,
                       depth, is_leaf
                ORDER BY depth DESC, blocker_id ASC
                """,
                {"agent": agent},
            ).fetchall()

        by_blocker: dict[str, dict[str, Any]] = {}
        for r in rows:
            bid = r["blocker_id"]
            if bid not in by_blocker:
                by_blocker[bid] = {
                    "id": bid,
                    "title": r["blocker_title"],
                    "status": r["blocker_status"],
                    "assigned_to": r["assigned_to"],
                    "unassigned": r["assigned_to"] is None,
                    "depth": int(r["depth"]),
                    "is_leaf": bool(r["is_leaf"]),
                    "blocks": [],
                }
            else:
                by_blocker[bid]["depth"] = max(by_blocker[bid]["depth"], int(r["depth"]))
                by_blocker[bid]["is_leaf"] = by_blocker[bid]["is_leaf"] and bool(r["is_leaf"])
            if r["blocked_task_id"] not in by_blocker[bid]["blocks"]:
                by_blocker[bid]["blocks"].append(r["blocked_task_id"])

        all_blockers = sorted(
            by_blocker.values(),
            key=lambda b: (-b["depth"], not b["unassigned"], b["id"]),
        )
        for b in all_blockers:
            b["blocks"].sort()

        deepest = [b for b in all_blockers if b["is_leaf"] or b["depth"] == 5]
        if not deepest and all_blockers:
            max_depth = max(b["depth"] for b in all_blockers)
            deepest = [b for b in all_blockers if b["depth"] == max_depth]

        unassigned_blockers = [b for b in all_blockers if b["unassigned"]]

        return {
            "agent": agent,
            "deepest_blockers": deepest,
            "unassigned_blockers": unassigned_blockers,
            "all_blockers": all_blockers,
            "contract_conflicts": contract_conflicts,
        }

    def handoff(
        self,
        from_agent: str,
        to_agent: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Transfer open tasks and active claims to another agent and return a context bundle."""
        self.heartbeat(from_agent)
        now_iso = fmt_ts(self._clock())
        with self._tx(write=True):
            self._conn.execute(
                """
                MERGE (src:Agent {name: $from_agent})
                MERGE (dst:Agent {name: $to_agent})
                ON CREATE SET dst.last_seen = $now
                CREATE (src)-[:HANDED_OFF {at: $now, note: $note}]->(dst)
                """,
                {
                    "from_agent": from_agent,
                    "to_agent": to_agent,
                    "now": now_iso,
                    "note": note,
                },
            )

            # Remove expired claims before transferring active ones.
            self._conn.execute(
                """
                MATCH ()-[r:CLAIMS]->(:File)
                WHERE r.expires_at <= $now
                DELETE r
                """,
                {"now": now_iso},
            )

            task_rows = self._conn.execute(
                """
                MATCH (t:Task)-[rel:ASSIGNED_TO]->(src:Agent {name: $from_agent})
                WHERE t.status <> 'done'
                MATCH (dst:Agent {name: $to_agent})
                DELETE rel
                CREATE (t)-[:ASSIGNED_TO]->(dst)
                RETURN t.id AS id, t.title AS title, t.status AS status, t.created_at AS created_at
                ORDER BY t.created_at ASC, t.id ASC
                """,
                {"from_agent": from_agent, "to_agent": to_agent},
            ).fetchall()

            task_ids = [r["id"] for r in task_rows]
            open_tasks: list[dict[str, Any]] = []
            if task_ids:
                enriched = self._conn.execute(
                    """
                    MATCH (t:Task)
                    WHERE t.id IN $task_ids
                    OPTIONAL MATCH (t)-[:TOUCHES]->(f:File)
                    OPTIONAL MATCH (t)-[:DEPENDS_ON]->(dep:Task)
                    RETURN t.id AS id, t.title AS title, t.status AS status,
                           t.created_at AS created_at,
                           collect(DISTINCT f.path) AS touches,
                           collect(DISTINCT dep.id) AS depends_on
                    ORDER BY t.created_at ASC, t.id ASC
                    """,
                    {"task_ids": task_ids},
                ).fetchall()
                open_tasks = [
                    {
                        "id": r["id"],
                        "title": r["title"],
                        "status": r["status"],
                        "created_at": r["created_at"],
                        "touches": sorted(_clean_list(r["touches"])),
                        "depends_on": sorted(_clean_list(r["depends_on"])),
                    }
                    for r in enriched
                ]

            claim_rows = self._conn.execute(
                """
                MATCH (src:Agent {name: $from_agent})-[r:CLAIMS]->(f:File)
                WHERE r.expires_at > $now
                MATCH (dst:Agent {name: $to_agent})
                WITH r, f, dst,
                     r.since AS since,
                     r.expires_at AS expires_at,
                     r.task_id AS task_id
                DELETE r
                CREATE (dst)-[:CLAIMS {
                    file_path: f.path,
                    since: since,
                    expires_at: expires_at,
                    task_id: task_id
                }]->(f)
                RETURN f.path AS path, task_id, since, expires_at
                ORDER BY f.path ASC
                """,
                {"from_agent": from_agent, "to_agent": to_agent, "now": now_iso},
            ).fetchall()

            claimed_files = [
                {
                    "path": r["path"],
                    "task_id": r["task_id"],
                    "since": r["since"],
                    "expires_at": r["expires_at"],
                }
                for r in claim_rows
            ]
            claimed_paths = [c["path"] for c in claimed_files]

            dec_rows = self._conn.execute(
                """
                MATCH (decider:Agent)-[:DECIDED]->(d:Decision)
                OPTIONAL MATCH (d)-[:ABOUT]->(f:File)
                OPTIONAL MATCH (d)-[:ABOUT]->(t:Task)
                OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
                OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
                WITH decider, d,
                     collect(DISTINCT f.path) AS about_paths,
                     collect(DISTINCT t.id) AS about_tasks,
                     collect(DISTINCT newer.id) AS superseded_by,
                     collect(DISTINCT older.id) AS supersedes
                WHERE decider.name = $from_agent
                   OR any(p IN about_paths WHERE p IN $claimed_paths)
                   OR any(tid IN about_tasks WHERE tid IN $task_ids)
                RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale,
                       d.created_at AS created_at, decider.name AS agent,
                       about_paths, about_tasks, supersedes, superseded_by
                ORDER BY d.created_at DESC, d.id ASC
                """,
                {
                    "from_agent": from_agent,
                    "claimed_paths": claimed_paths,
                    "task_ids": task_ids,
                },
            ).fetchall()

            recent_decisions: list[dict[str, Any]] = []
            rejected_decisions: list[dict[str, Any]] = []
            for r in dec_rows:
                superseded_by = sorted(_clean_list(r["superseded_by"]))
                entry = {
                    "id": r["id"],
                    "summary": r["summary"],
                    "rationale": r["rationale"],
                    "created_at": r["created_at"],
                    "agent": r["agent"],
                    "about_paths": sorted(_clean_list(r["about_paths"])),
                    "about_tasks": sorted(_clean_list(r["about_tasks"])),
                    "supersedes": sorted(_clean_list(r["supersedes"])),
                    "superseded_by": superseded_by,
                }
                if superseded_by:
                    rejected_decisions.append(entry)
                else:
                    recent_decisions.append(entry)

            self._record_event(
                "handoff",
                agent=from_agent,
                summary=(
                    f"{from_agent} → {to_agent} handoff "
                    f"({len(open_tasks)} tasks, {len(claimed_files)} claims)"
                    + (f": {note}" if note else "")
                ),
                details={
                    "from_agent": from_agent,
                    "to_agent": to_agent,
                    "note": note,
                    "tasks": [t["id"] for t in open_tasks],
                    "paths": claimed_paths,
                },
                ts=now_iso,
            )

            return {
                "from_agent": from_agent,
                "to_agent": to_agent,
                "at": now_iso,
                "note": note,
                "open_tasks": open_tasks,
                "claimed_files": claimed_files,
                "recent_decisions": recent_decisions,
                "rejected_decisions": rejected_decisions,
            }

    def complete_task(
        self,
        task_id: str,
        agent: str | None = None,
        release_claims: bool = True,
    ) -> dict[str, Any]:
        """Mark a task as done and optionally release claims associated with it."""
        if agent is not None:
            self.heartbeat(agent)
        with self._tx(write=True):
            rows = self._conn.execute(
                """
                MATCH (t:Task {id: $task_id})
                SET t.status = 'done'
                RETURN t.id AS id, t.title AS title, t.status AS status
                """,
                {"task_id": task_id},
            ).fetchall()
            if not rows:
                raise ValueError(f"Task not found: {task_id}")

            released: list[str] = []
            if release_claims:
                if agent is not None:
                    rel_rows = self._conn.execute(
                        """
                        MATCH (a:Agent {name: $agent})-[r:CLAIMS]->(f:File)
                        WHERE r.task_id = $task_id
                        WITH r, f.path AS path
                        DELETE r
                        RETURN path
                        ORDER BY path ASC
                        """,
                        {"agent": agent, "task_id": task_id},
                    ).fetchall()
                else:
                    rel_rows = self._conn.execute(
                        """
                        MATCH ()-[r:CLAIMS]->(f:File)
                        WHERE r.task_id = $task_id
                        WITH r, f.path AS path
                        DELETE r
                        RETURN path
                        ORDER BY path ASC
                        """,
                        {"task_id": task_id},
                    ).fetchall()
                released = [r["path"] for r in rel_rows]

            if released:
                self._record_event(
                    "release",
                    agent=agent,
                    summary=f"Released {', '.join(released)} on completing {task_id}",
                    details={"paths": released, "task_id": task_id},
                )

            return {
                "id": rows[0]["id"],
                "title": rows[0]["title"],
                "status": rows[0]["status"],
                "released_claims": released,
            }

    def record_commit(
        self,
        sha: str,
        message: str,
        files: list[str],
        task_id: str | None = None,
        *,
        agent: str | None = None,
        source: str = "agent",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Record a SHA once, preserving its original links and event on replay."""
        if agent is not None and source == "agent":
            self.heartbeat(agent)
        if not sha or not sha.strip():
            raise ValueError("Commit sha must be non-empty")
        now_iso = fmt_ts(self._clock())

        sha = sha.strip()
        with self._tx(write=True):
            # Agents often report abbreviated SHAs while the hook records full
            # ones. Treat a unique prefix match (>= 7 hex chars) as the same commit
            # and keep the longest SHA on the node.
            if len(sha) >= 7:
                prefix_rows = self._conn.execute(
                    """
                    MATCH (c:Commit)
                    WHERE size(c.sha) >= 7 AND (c.sha STARTS WITH $sha OR $sha STARTS WITH c.sha)
                    RETURN c.sha AS sha
                    """,
                    {"sha": sha},
                ).fetchall()
                if len(prefix_rows) == 1:
                    known = prefix_rows[0]["sha"]
                    if len(sha) > len(known):
                        self._conn.execute(
                            "MATCH (c:Commit {sha: $old}) SET c.sha = $new",
                            {"old": known, "new": sha},
                        )
                    else:
                        sha = known
            existing = self._conn.execute(
                """
                MATCH (c:Commit {sha: $sha})
                OPTIONAL MATCH (t:Task)-[:PRODUCED]->(c)
                OPTIONAL MATCH (c)-[:TOUCHES]->(f:File)
                RETURN c.sha AS sha, c.message AS message, c.created_at AS created_at,
                       t.id AS task_id, collect(DISTINCT f.path) AS files
                """,
                {"sha": sha},
            ).fetchall()
            if existing:
                stored = dict(existing[0])
                stored["files"] = sorted(_clean_list(stored["files"]))
                return stored

            unique_files = _file_paths(files)
            row = self._conn.execute(
                """
                CREATE (c:Commit {sha: $sha, message: $message, created_at: $created_at, source: $source})
                RETURN c.sha AS sha, c.message AS message, c.created_at AS created_at
                """,
                {"sha": sha, "message": message, "created_at": created_at or now_iso, "source": source},
            ).single()

            if unique_files:
                self._conn.execute(
                    """
                    MATCH (c:Commit {sha: $sha})
                    UNWIND $files AS path
                    MERGE (f:File {path: path})
                    MERGE (c)-[:TOUCHES]->(f)
                    """,
                    {"sha": sha, "files": unique_files},
                )

            commit_agent: str | None = None
            if task_id is not None:
                t_rows = self._conn.execute(
                    """
                    MATCH (t:Task {id: $task_id}), (c:Commit {sha: $sha})
                    MERGE (t)-[:PRODUCED]->(c)
                    WITH t
                    OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(a:Agent)
                    RETURN t.id AS task_id, a.name AS agent
                    """,
                    {"task_id": task_id, "sha": sha},
                ).fetchall()
                if not t_rows:
                    raise ValueError(f"Task not found: {task_id}")
                commit_agent = t_rows[0]["agent"]

            if source != "history":
                task_tag = f" [{task_id}]" if task_id else ""
                self._record_event(
                    "commit",
                    agent=agent if agent is not None else commit_agent,
                    summary=f"commit {sha[:7]}{task_tag}: {message}",
                    details={
                        "sha": sha,
                        "message": message,
                        "files": unique_files,
                        "task_id": task_id,
                    },
                    ts=now_iso,
                )

        return {
            "sha": row["sha"],
            "message": row["message"],
            "created_at": row["created_at"],
            "files": unique_files,
            "task_id": task_id,
        }

    def ingest_pending_commits(self, store_path: str | Path) -> list[dict[str, Any]]:
        """Record commits a git hook queued while this store was locked."""
        from agentboard.hooks import drain_pending_commits

        if self.read_only:
            return []
        return drain_pending_commits(self, store_path)

    def board_snapshot(self) -> dict[str, Any]:
        """Return a complete snapshot of the board for dashboards and status views."""
        now = self._clock()
        now_iso = fmt_ts(now)
        cutoff = fmt_ts(now - timedelta(seconds=self.lease_seconds))
        with self._tx(write=False):
            agent_rows = self._conn.execute(
                """
                MATCH (a:Agent)
                OPTIONAL MATCH (t:Task)-[:ASSIGNED_TO]->(a)
                OPTIONAL MATCH (a)-[c:CLAIMS]->(f:File)
                WITH a,
                     collect(DISTINCT CASE WHEN t IS NOT NULL AND t.status <> 'done' THEN t.id ELSE NULL END) AS open_tasks,
                     collect(DISTINCT CASE WHEN c IS NOT NULL AND c.expires_at > $now THEN f.path ELSE NULL END) AS active_claims
                RETURN a.name AS name, a.last_seen AS last_seen, open_tasks, active_claims
                ORDER BY a.name ASC
                """,
                {"now": now_iso},
            ).fetchall()

            agents = [
                {
                    "name": r["name"],
                    "last_seen": r["last_seen"],
                    "stale": r["last_seen"] is not None and r["last_seen"] < cutoff,
                    "open_tasks": sorted(_clean_list(r["open_tasks"])),
                    "active_claims": sorted(_clean_list(r["active_claims"])),
                }
                for r in agent_rows
            ]

            task_rows = self._conn.execute(
                """
                MATCH (t:Task)
                OPTIONAL MATCH (t)-[:ASSIGNED_TO]->(a:Agent)
                OPTIONAL MATCH (t)-[:DEPENDS_ON]->(dep:Task)
                OPTIONAL MATCH (t)-[:TOUCHES]->(f:File)
                RETURN t.id AS id, t.title AS title, t.status AS status,
                       t.created_at AS created_at, a.name AS assigned_to,
                       collect(DISTINCT dep.id) AS depends_on,
                       collect(DISTINCT f.path) AS touches
                ORDER BY t.created_at ASC, t.id ASC
                """
            ).fetchall()

            tasks = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "assigned_to": r["assigned_to"],
                    "depends_on": sorted(_clean_list(r["depends_on"])),
                    "touches": sorted(_clean_list(r["touches"])),
                }
                for r in task_rows
            ]

            claim_rows = self._conn.execute(
                """
                MATCH (a:Agent)-[r:CLAIMS]->(f:File)
                WHERE r.expires_at > $now
                RETURN a.name AS agent, f.path AS path, r.task_id AS task_id,
                       r.since AS since, r.expires_at AS expires_at
                ORDER BY f.path ASC
                """,
                {"now": now_iso},
            ).fetchall()

            claims = [
                {
                    "agent": r["agent"],
                    "path": r["path"],
                    "task_id": r["task_id"],
                    "since": r["since"],
                    "expires_at": r["expires_at"],
                }
                for r in claim_rows
            ]

            dec_rows = self._conn.execute(
                """
                MATCH (a:Agent)-[:DECIDED]->(d:Decision)
                OPTIONAL MATCH (d)-[:ABOUT]->(f:File)
                OPTIONAL MATCH (d)-[:ABOUT]->(s:Symbol)
                OPTIONAL MATCH (d)-[:ABOUT]->(t:Task)
                OPTIONAL MATCH (d)-[:SUPERSEDES]->(older:Decision)
                OPTIONAL MATCH (newer:Decision)-[:SUPERSEDES]->(d)
                RETURN d.id AS id, d.summary AS summary, d.rationale AS rationale,
                       d.created_at AS created_at, a.name AS agent,
                       collect(DISTINCT f.path) AS about_paths,
                       collect(DISTINCT t.id) AS about_tasks,
                       collect(DISTINCT s.id) AS about_symbols,
                       collect(DISTINCT older.id) AS supersedes,
                       collect(DISTINCT newer.id) AS superseded_by
                ORDER BY d.created_at ASC, d.id ASC
                """
            ).fetchall()

            decisions = []
            for r in dec_rows:
                superseded_by = sorted(_clean_list(r["superseded_by"]))
                decisions.append(
                    {
                        "id": r["id"],
                        "summary": r["summary"],
                        "rationale": r["rationale"],
                        "created_at": r["created_at"],
                        "agent": r["agent"],
                        "about_paths": sorted(_clean_list(r["about_paths"])),
                        "about_tasks": sorted(_clean_list(r["about_tasks"])),
                        "about_symbols": sorted(_clean_list(r["about_symbols"])),
                        "supersedes": sorted(_clean_list(r["supersedes"])),
                        "superseded_by": superseded_by,
                        "active": len(superseded_by) == 0,
                    }
                )

            commit_rows = self._conn.execute(
                """
                MATCH (c:Commit)
                OPTIONAL MATCH (t:Task)-[:PRODUCED]->(c)
                OPTIONAL MATCH (c)-[:TOUCHES]->(f:File)
                RETURN c.sha AS sha, c.message AS message, c.created_at AS created_at,
                       coalesce(c.source, 'agent') AS source, t.id AS task_id, collect(DISTINCT f.path) AS files
                ORDER BY c.created_at ASC, c.sha ASC
                """
            ).fetchall()

            commits = [
                {
                    "sha": r["sha"],
                    "source": r["source"],
                    "message": r["message"],
                    "created_at": r["created_at"],
                    "task_id": r["task_id"],
                    "files": sorted(_clean_list(r["files"])),
                }
                for r in commit_rows
            ]

            handoff_rows = self._conn.execute(
                """
                MATCH (src:Agent)-[h:HANDED_OFF]->(dst:Agent)
                RETURN src.name AS from_agent, dst.name AS to_agent,
                       h.at AS at, h.note AS note
                ORDER BY h.at ASC
                """
            ).fetchall()

            handoffs = [
                {
                    "from_agent": r["from_agent"],
                    "to_agent": r["to_agent"],
                    "at": r["at"],
                    "note": r["note"],
                }
                for r in handoff_rows
            ]

            claimed_paths = [c["path"] for c in claims]
            imports = self._conn.execute("""
                MATCH (a:File)-[:IMPORTS]->(b:File)
                WHERE a.path IN $paths AND b.path IN $paths
                RETURN a.path AS source, b.path AS target ORDER BY source, target
            """, {"paths": claimed_paths}).data()

            file_rows = self._conn.execute(
                """
                MATCH (f:File)
                RETURN f.path AS path
                ORDER BY f.path ASC
                """
            ).fetchall()
            files = [r["path"] for r in file_rows]

            interfaces = self._conn.execute(
                """
                MATCH (t:Task)-[r:PROVIDES|REQUIRES]->(i:Interface)
                WITH t, r, i ORDER BY t.id, type(r)
                RETURN i.name AS name, collect({task_id: t.id, kind: type(r),
                       fields: r.fields, agent: r.agent, at: r.at}) AS declarations
                ORDER BY name
                """
            ).data()

            event_count_row = self._conn.execute(
                "MATCH (e:Event) RETURN count(e) AS n, coalesce(max(e.seq), 0) AS latest_seq"
            ).single()

            return {
                "generated_at": now_iso,
                "agents": agents,
                "tasks": tasks,
                "claims": claims,
                "decisions": decisions,
                "commits": commits,
                "handoffs": handoffs,
                "files": files,
                "imports": imports,
                "interfaces": interfaces,
                "contract_conflicts": self._contract_conflicts_in_tx(),
                "event_count": int(event_count_row["n"] or 0),
                "latest_event_seq": int(event_count_row["latest_seq"] or 0),
            }

    def read_query(
        self,
        cypher: str,
        params: dict[str, Any] | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Run a read-only Cypher query with a hard LIMIT cap."""
        if not cypher or not cypher.strip():
            raise ValueError("Cypher query must be non-empty")
        stripped = _strip_cypher_literals(cypher)
        if _WRITE_KEYWORD_RE.search(stripped):
            raise ValueError("Only read-only Cypher queries are allowed")

        capped_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        with self._tx(write=False):
            cur = self._conn.execute(cypher, params or {})
            columns = list(cur.columns)
            fetched = cur.fetchmany(capped_limit + 1)
            summary = cur.consume()
            if summary.query_type != "r":
                raise ValueError(
                    f"Only read-only Cypher queries are allowed (got query_type={summary.query_type!r})"
                )
            truncated = len(fetched) > capped_limit
            rows = [_to_jsonable(r.to_dict()) for r in fetched[:capped_limit]]
            return {
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "limit": capped_limit,
                "truncated": truncated,
            }
