"""Tests for embeddings, Relate vector index recall_decisions, why() related, backfill, and demo freshness."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import relate

from agentboard.cli import DEMO_CLAIM_TTL_MINUTES, main as cli_main, seed_demo_board
from agentboard.embeddings import (
    HashEmbedder,
    OpenAICompatEmbedder,
    get_default_embedder,
)
from agentboard.store import Board


def test_hash_embedder_deterministic_normalized_and_semantic() -> None:
    emb = HashEmbedder(256)
    v1 = emb.embed("should we cache in memory?")
    v2 = emb.embed("should we cache in memory?")
    assert v1 == v2
    assert len(v1) == 256
    assert abs(math.sqrt(sum(x * x for x in v1)) - 1.0) < 1e-6

    # Empty / stop-word-only input still produces a valid non-zero unit vector
    v_empty = emb.embed("")
    assert len(v_empty) == 256
    assert abs(math.sqrt(sum(x * x for x in v_empty)) - 1.0) < 1e-6

    # Caching query should be closer to a caching decision than an auth cookie decision
    v_cache = emb.embed("Avoid in-memory caching for todos; use Redis or database query cache")
    v_auth = emb.embed("Store JWT access tokens in httpOnly SameSite cookies for XSS protection")
    dot_cache = sum(a * b for a, b in zip(v1, v_cache))
    dot_auth = sum(a * b for a, b in zip(v1, v_auth))
    assert dot_cache > dot_auth


def test_openai_compat_embedder_env_and_http(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without env vars, default embedder is HashEmbedder
    for key in ("AGENTBOARD_EMBED_URL", "AGENTBOARD_EMBED_MODEL", "AGENTBOARD_EMBED_KEY", "AGENTBOARD_EMBED_DIM"):
        monkeypatch.delenv(key, raising=False)
    assert isinstance(get_default_embedder(), HashEmbedder)

    # With env vars, OpenAICompatEmbedder is selected
    monkeypatch.setenv("AGENTBOARD_EMBED_URL", "https://embed.example.test/v1")
    monkeypatch.setenv("AGENTBOARD_EMBED_MODEL", "test-embed-3")
    monkeypatch.setenv("AGENTBOARD_EMBED_KEY", "secret-key")
    monkeypatch.setenv("AGENTBOARD_EMBED_DIM", "4")

    emb = get_default_embedder()
    assert isinstance(emb, OpenAICompatEmbedder)
    assert emb.dimensions == 4
    assert emb.name == "openai-compat:test-embed-3"

    captured: dict[str, Any] = {}

    class _FakeResp:
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "data": [
                        {"index": 1, "embedding": [0.0, 3.0, 4.0, 0.0]},
                        {"index": 0, "embedding": [3.0, 4.0, 0.0, 0.0]},
                    ]
                }
            ).encode("utf-8")

    def _fake_urlopen(req: Any, timeout: float = 0) -> _FakeResp:
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    vecs = emb.embed_many(["first", "second"])
    assert captured["url"] == "https://embed.example.test/v1/embeddings"
    assert captured["auth"] == "Bearer secret-key"
    assert captured["body"] == {"model": "test-embed-3", "input": ["first", "second"]}
    assert vecs[0] == pytest.approx([0.6, 0.8, 0.0, 0.0])
    assert vecs[1] == pytest.approx([0.0, 0.6, 0.8, 0.0])


def test_recall_decisions_vector_index_and_one_hop_expansion(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        seed_demo_board(board)
        board.log_decision(
            agent="claude",
            summary="Do not cache todos in process memory; use Redis or DB queries",
            rationale="In-memory caching drifts across workers and breaks consistency after mutations.",
            about_paths=["backend/api/todos.py", "backend/db.py"],
            about_task="T-3",
            decision_id="D-5",
        )

        res = board.recall_decisions("should we cache in memory?", k=5)
        assert res["backend"] == "relate_vector_index"
        assert res["embedder"] == "hash-256"
        assert len(res["results"]) == 5

        top = res["results"][0]
        assert top["id"] == "D-5"
        assert top["agent"] == "claude"
        assert top["about_paths"] == ["backend/api/todos.py", "backend/db.py"]
        assert top["about_tasks"] == ["T-3"]
        assert top["superseded"] is False
        assert top["active"] is True
        # Commits touching backend/api/todos.py and backend/db.py should be expanded in same query
        commit_shas = {c["sha"] for c in top["commits"]}
        assert {"a1b2c3d", "e4f5a6b", "c7d8e9f"}.issubset(commit_shas)

        # Superseded decision D-1 should show superseded=True and superseded_by=['D-3']
        by_id = {r["id"]: r for r in res["results"]}
        assert by_id["D-1"]["superseded"] is True
        assert by_id["D-1"]["active"] is False
        assert by_id["D-1"]["superseded_by"] == ["D-3"]

        # Read-only reopen can also query the native Relate vector index
        board.flush()
        with Board.open(store, read_only=True) as ro:
            ro_res = ro.recall_decisions("JWT cookie authentication XSS", k=3)
            assert ro_res["backend"] == "relate_vector_index"
            assert ro_res["results"][0]["id"] == "D-4"


def test_recall_promotes_identifier_missed_by_vectors(monkeypatch):
    monkeypatch.setattr("agentboard.store.MAX_QUERY_LIMIT", 1)
    query = "change module_inventory output"
    with Board.open(":memory:") as board:
        board.log_decision("dev", "Change output", "Change the format of command output.", decision_id="format")
        board.log_decision("dev", "Preserve historical records",
                           "Auditors rely on the frozen module_inventory ledger.", decision_id="audit")
        assert board.recall_decisions(query, k=1, ranker="vector")["results"][0]["id"] == "format"
        assert board.recall_decisions(query, k=1)["results"][0]["id"] == "audit"


def test_why_includes_up_to_3_related_decisions_about_other_files(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [
                {"id": "T-1", "title": "Add JWT auth middleware", "touches": ["backend/auth.py"]},
                {"id": "T-2", "title": "Protect API routes with JWT", "touches": ["backend/api/todos.py"]},
            ]
        )
        board.log_decision(
            agent="claude",
            summary="Protect todo endpoints with JWT cookie authentication dependency",
            rationale="Every todo mutation must verify the JWT access token from the request cookie.",
            about_paths=["backend/api/todos.py"],
            about_task="T-2",
            decision_id="D-direct",
        )
        # 4 decisions on OTHER files
        board.log_decision(
            agent="gemini",
            summary="Store JWT access tokens in httpOnly SameSite cookies",
            rationale="Protects JWT authentication cookies against XSS attacks in the browser.",
            about_paths=["backend/auth.py"],
            about_task="T-1",
            decision_id="D-other-1",
        )
        board.log_decision(
            agent="codex",
            summary="Send credentials include on fetch requests for cookie authentication",
            rationale="Frontend fetch client must forward httpOnly JWT cookies on API calls.",
            about_paths=["frontend/src/api.ts"],
            decision_id="D-other-2",
        )
        board.log_decision(
            agent="claude",
            summary="Use SQLAlchemy 2.0 ORM with Alembic schema migrations",
            rationale="Typed models and repeatable migrations for todo and user tables.",
            about_paths=["backend/db.py"],
            decision_id="D-other-3",
        )
        board.log_decision(
            agent="codex",
            summary="Add keyboard shortcuts for task list navigation",
            rationale="Improves power-user ergonomics in the React UI.",
            about_paths=["frontend/src/Filters.tsx"],
            decision_id="D-other-4",
        )

        info = board.why("backend/api/todos.py")
        assert [d["id"] for d in info["decisions"]] == ["D-direct"]
        related = info["related"]
        assert 1 <= len(related) <= 3
        # Must exclude direct decision and only include decisions about other files
        assert all(r["id"] != "D-direct" for r in related)
        assert all("backend/api/todos.py" not in r["about_paths"] for r in related)
        assert all(r["label"] == "related" for r in related)
        # Auth cookie decisions should rank at the top of related
        assert related[0]["id"] in {"D-other-1", "D-other-2"}


def test_startup_backfill_populates_missing_embeddings(tmp_path: Path) -> None:
    store = tmp_path / "board"
    # Simulate a legacy Phase 1 store with a Decision node that has NO embedding property
    conn = relate.connect(str(store))
    conn.execute(
        """
        CREATE (a:Agent {name: 'claude'})
        CREATE (f:File {path: 'backend/cache.py'})
        CREATE (d:Decision {
            id: 'D-legacy',
            summary: 'Keep caching out of process memory and use Redis',
            rationale: 'Multiple worker processes need shared cache state',
            created_at: '2026-01-01T00:00:00.000000Z'
        })
        CREATE (a)-[:DECIDED]->(d)-[:ABOUT]->(f)
        """
    )
    conn.flush()
    conn.close()

    # Opening Board must backfill D-legacy's embedding automatically on startup
    with Board.open(store) as board:
        res = board.recall_decisions("should we cache in memory?", k=3)
        assert res["backend"] == "relate_vector_index"
        assert len(res["results"]) == 1
        assert res["results"][0]["id"] == "D-legacy"
        assert res["results"][0]["about_paths"] == ["backend/cache.py"]
        # Subsequent backfill call should be a no-op (0 updated)
        assert board.backfill_embeddings() == 0


def test_seed_demo_freshness_ttl_and_reset(tmp_path: Path) -> None:
    store = tmp_path / "board"
    assert cli_main(["seed-demo", "--db", str(store)]) == 0
    with Board.open(store) as board:
        board.register_agent("temporary-agent")
        snap = board.board_snapshot()
        assert len(snap["claims"]) == 5
        now = datetime.now(timezone.utc)
        for claim in snap["claims"]:
            exp = datetime.fromisoformat(claim["expires_at"].replace("Z", "+00:00"))
            # Should be ~30 days out (at least 29 days remaining)
            assert exp - now > timedelta(days=29)
        assert DEMO_CLAIM_TTL_MINUTES == 30 * 24 * 60

    # --reset wipes temporary-agent and recreates clean demo board
    assert cli_main(["seed-demo", "--reset", "--db", str(store)]) == 0
    with Board.open(store, read_only=True) as board:
        snap = board.board_snapshot()
        assert [a["name"] for a in snap["agents"]] == ["claude", "codex", "gemini"]
        assert len(snap["claims"]) == 5
        assert len(snap["decisions"]) == 4
