"""Tests for agentboard.store.Board."""

from __future__ import annotations

from pathlib import Path

import pytest
import relate

from agentboard.store import Board


def test_claim_conflict_and_alternatives(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.register_agent("claude")
        board.register_agent("codex")
        board.plan_tasks(
            [
                {"id": "T-1", "title": "Build auth module", "touches": ["src/auth.py"]},
                {"id": "T-2", "title": "Write README docs", "touches": ["README.md"]},
                {"id": "T-3", "title": "Add CI workflow", "touches": [".github/ci.yml"]},
                {"id": "T-4", "title": "Add linting config", "touches": ["ruff.toml"]},
                {"id": "T-5", "title": "Extra unassigned task", "touches": ["extra.py"]},
                {
                    "id": "T-6",
                    "title": "Blocked downstream task",
                    "depends_on": ["T-1"],
                    "touches": ["src/routes.py"],
                },
            ]
        )
        board.take_task("claude", "T-1")

        win = board.claim_files("claude", ["src/auth.py"], task_id="T-1", ttl_minutes=30)
        assert win["granted"] is True
        assert win["conflict"] is False
        assert win["paths"] == ["src/auth.py"]

        lose = board.claim_files("codex", ["src/auth.py", "src/other.py"], task_id="T-2", ttl_minutes=30)
        assert lose["granted"] is False
        assert lose["conflict"] is True
        assert lose["holder"] == "claude"
        assert lose["task_id"] == "T-1"
        assert lose["task_title"] == "Build auth module"
        assert len(lose["conflicts"]) == 1
        assert lose["conflicts"][0]["path"] == "src/auth.py"

        # Atomic: codex must not have claimed src/other.py either
        snap = board.board_snapshot()
        assert [c["path"] for c in snap["claims"]] == ["src/auth.py"]

        # Up to 3 unblocked, unassigned alternative tasks (T-1 is assigned, T-6 is blocked)
        alt_ids = [a["id"] for a in lose["alternatives"]]
        assert len(alt_ids) == 3
        assert "T-1" not in alt_ids
        assert "T-6" not in alt_ids


def test_claim_unique_constraint_enforced_by_relate(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.register_agent("claude")
        board.register_agent("codex")
        board.claim_files("claude", ["src/app.py"], ttl_minutes=30)

        # Directly attempting a second :CLAIMS edge with the same file_path must fail at DB constraint level.
        with pytest.raises(relate.IntegrityError):
            with board._tx(write=True):
                board._conn.execute(
                    """
                    MATCH (a:Agent {name: $agent}), (f:File {path: $path})
                    CREATE (a)-[:CLAIMS {
                        file_path: $path,
                        since: '2026-01-01T00:00:00.000000Z',
                        expires_at: '2099-01-01T00:00:00.000000Z',
                        task_id: null
                    }]->(f)
                    """,
                    {"agent": "codex", "path": "src/app.py"},
                )


def test_expired_claim_is_treated_as_free(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.register_agent("claude")
        board.register_agent("codex")

        # Claim with negative TTL -> already expired
        first = board.claim_files("claude", ["src/expired.py"], ttl_minutes=-5)
        assert first["granted"] is True

        # Snapshot and why() must not show expired claim as active
        assert board.board_snapshot()["claims"] == []
        assert board.why("src/expired.py")["current_claim"] is None

        # Another agent can immediately claim it
        second = board.claim_files("codex", ["src/expired.py"], ttl_minutes=30)
        assert second["granted"] is True
        assert second["agent"] == "codex"

        snap = board.board_snapshot()
        assert len(snap["claims"]) == 1
        assert snap["claims"][0]["agent"] == "codex"
        assert snap["claims"][0]["path"] == "src/expired.py"


def test_why_returns_decisions_agents_and_commits(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [{"id": "T-1", "title": "Implement storage layer", "assigned_to": "claude"}]
        )
        d1 = board.log_decision(
            agent="claude",
            summary="Start with raw sqlite3",
            rationale="Minimal dependencies for spike",
            about_paths=["src/db.py"],
            about_task="T-1",
            decision_id="D-1",
        )
        d2 = board.log_decision(
            agent="gemini",
            summary="Migrate to SQLAlchemy 2.0",
            rationale="Needed migrations and typed models",
            about_paths=["src/db.py"],
            about_task="T-1",
            supersedes=d1["id"],
            decision_id="D-2",
        )
        board.record_commit(
            sha="deadbeef",
            message="feat: add SQLAlchemy engine",
            files=["src/db.py", "src/models.py"],
            task_id="T-1",
        )

        info = board.why("src/db.py")
        assert info["path"] == "src/db.py"
        assert len(info["decisions"]) == 2
        assert info["decisions"][0]["id"] == "D-1"
        assert info["decisions"][0]["agent"] == "claude"
        assert info["decisions"][0]["active"] is False
        assert info["decisions"][0]["superseded_by"] == ["D-2"]
        assert info["decisions"][1]["id"] == d2["id"]
        assert info["decisions"][1]["agent"] == "gemini"
        assert info["decisions"][1]["active"] is True
        assert info["decisions"][1]["supersedes"] == ["D-1"]

        assert len(info["commits"]) == 1
        assert info["commits"][0]["sha"] == "deadbeef"
        assert info["commits"][0]["task_id"] == "T-1"
        assert info["commits"][0]["agent"] == "claude"


def test_whats_blocking_me_finds_deepest_blocker(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [
                {"id": "T-0", "title": "Already finished base", "status": "done"},
                {"id": "T-1", "title": "Root unassigned blocker", "status": "todo", "depends_on": ["T-0"]},
                {
                    "id": "T-2",
                    "title": "Mid layer API",
                    "status": "in_progress",
                    "assigned_to": "codex",
                    "depends_on": ["T-1"],
                },
                {
                    "id": "T-3",
                    "title": "Service integration",
                    "status": "blocked",
                    "assigned_to": "gemini",
                    "depends_on": ["T-2"],
                },
                {
                    "id": "T-4",
                    "title": "Frontend screen",
                    "status": "blocked",
                    "assigned_to": "claude",
                    "depends_on": ["T-3"],
                },
            ]
        )

        res = board.whats_blocking_me("claude")
        assert res["agent"] == "claude"
        # Deepest blocker is T-1 (depth 3 from T-4, unassigned, T-0 is done so T-1 is leaf)
        assert [b["id"] for b in res["deepest_blockers"]] == ["T-1"]
        assert res["deepest_blockers"][0]["depth"] == 3
        assert res["deepest_blockers"][0]["unassigned"] is True
        assert res["deepest_blockers"][0]["blocks"] == ["T-4"]
        assert [b["id"] for b in res["unassigned_blockers"]] == ["T-1"]
        # T-0 is done so it must not appear in blockers
        all_ids = [b["id"] for b in res["all_blockers"]]
        assert "T-0" not in all_ids
        assert set(all_ids) == {"T-1", "T-2", "T-3"}


def test_handoff_transfers_open_tasks_and_claims_with_context_bundle(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [
                {"id": "T-done", "title": "Completed setup", "status": "done", "assigned_to": "claude"},
                {
                    "id": "T-open",
                    "title": "Finish endpoints",
                    "status": "in_progress",
                    "assigned_to": "claude",
                    "touches": ["backend/api.py"],
                },
            ]
        )
        board.claim_files("claude", ["backend/api.py"], task_id="T-open", ttl_minutes=30)
        board.claim_files("claude", ["backend/stale.py"], task_id="T-open", ttl_minutes=-1)

        d_old = board.log_decision(
            agent="claude",
            summary="Use Flask",
            rationale="Familiar",
            about_paths=["backend/api.py"],
            about_task="T-open",
            decision_id="D-old",
        )
        board.log_decision(
            agent="claude",
            summary="Use FastAPI instead of Flask",
            rationale="Native async + Pydantic validation",
            about_paths=["backend/api.py"],
            about_task="T-open",
            supersedes=d_old["id"],
            decision_id="D-new",
        )

        bundle = board.handoff("claude", "gemini", note="Context limit reached; tests still pending")
        assert bundle["from_agent"] == "claude"
        assert bundle["to_agent"] == "gemini"
        assert bundle["note"] == "Context limit reached; tests still pending"

        # Only open task transferred, not done task
        assert [t["id"] for t in bundle["open_tasks"]] == ["T-open"]
        # Only active claim transferred, expired claim dropped
        assert [c["path"] for c in bundle["claimed_files"]] == ["backend/api.py"]
        # Recent (active) vs rejected (superseded) decisions separated cleanly
        assert [d["id"] for d in bundle["recent_decisions"]] == ["D-new"]
        assert [d["id"] for d in bundle["rejected_decisions"]] == ["D-old"]

        # Verify graph state after handoff
        snap = board.board_snapshot()
        tasks_by_id = {t["id"]: t for t in snap["tasks"]}
        assert tasks_by_id["T-open"]["assigned_to"] == "gemini"
        assert tasks_by_id["T-done"]["assigned_to"] == "claude"
        assert len(snap["claims"]) == 1
        assert snap["claims"][0]["agent"] == "gemini"
        assert snap["claims"][0]["path"] == "backend/api.py"
        assert len(snap["handoffs"]) == 1


def test_persistence_across_reopen_and_read_only_beside_writer(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.register_agent("claude")
        board.plan_tasks([{"id": "T-1", "title": "Persist me", "assigned_to": "claude"}])
        board.claim_files("claude", ["src/main.py"], task_id="T-1", ttl_minutes=60)
        board.log_decision(
            agent="claude",
            summary="Use JSON directory store",
            rationale="Diffable in git",
            about_paths=["src/main.py"],
            decision_id="D-1",
        )
        board.record_commit("abc1234", "init", ["src/main.py"], task_id="T-1")
        board.flush()

        # Verify directory store uses json codec
        assert (store / "graph.json").exists()
        assert (store / "manifest.json").exists()

        # Open read-only beside the active writer
        with Board.open(store, read_only=True) as ro:
            ro_snap = ro.board_snapshot()
            assert len(ro_snap["tasks"]) == 1
            assert ro_snap["tasks"][0]["title"] == "Persist me"
            with pytest.raises(RuntimeError):
                ro.register_agent("forbidden")

    # Reopen after full close and verify all data survived
    with Board.open(store) as reopened:
        snap = reopened.board_snapshot()
        assert [a["name"] for a in snap["agents"]] == ["claude"]
        assert [t["id"] for t in snap["tasks"]] == ["T-1"]
        assert [c["path"] for c in snap["claims"]] == ["src/main.py"]
        assert [d["id"] for d in snap["decisions"]] == ["D-1"]
        assert [cm["sha"] for cm in snap["commits"]] == ["abc1234"]


def test_complete_task_release_and_read_query(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [
                {"id": "T-1", "title": "Task 1"},
                {"id": "T-2", "title": "Task 2"},
                {"id": "T-3", "title": "Task 3"},
            ]
        )
        board.take_task("claude", "T-1")
        board.claim_files("claude", ["a.py", "b.py"], task_id="T-1", ttl_minutes=30)

        rel = board.release("claude", ["a.py"])
        assert rel["released"] == ["a.py"]

        done = board.complete_task("T-1")
        assert done["status"] == "done"
        assert done["released_claims"] == ["b.py"]
        assert board.board_snapshot()["claims"] == []

        # Read-only query with LIMIT cap
        qres = board.read_query("MATCH (t:Task) RETURN t.id AS id ORDER BY id", limit=2)
        assert qres["row_count"] == 2
        assert qres["truncated"] is True
        assert [r["id"] for r in qres["rows"]] == ["T-1", "T-2"]

        # Write query must be rejected
        with pytest.raises(ValueError, match="read-only"):
            board.read_query("CREATE (a:Agent {name: 'evil'}) RETURN a")


def test_take_task_denies_completed_task() -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([{"id": "T-1", "title": "Finished", "assigned_to": "claude"}])
        board.complete_task("T-1")
        for agent in ("codex", "claude"):
            denied = board.take_task(agent, "T-1")
            assert denied["ok"] is False
            assert denied["reason"] == "already_done"
        task = board.board_snapshot()["tasks"][0]
        assert (task["status"], task["assigned_to"]) == ("done", "claude")


def test_claim_files_denies_missing_task() -> None:
    with Board.open(":memory:") as board:
        for paths in (["a.py"], []):
            denied = board.claim_files("codex", paths, task_id="missing")
            assert denied["granted"] is False
            assert denied["reason"] == "task_not_found"
        assert board.board_snapshot()["claims"] == []


def test_replan_preserves_status_unless_explicitly_changed() -> None:
    with Board.open(":memory:") as board:
        spec = {"id": "T-1", "title": "Original"}
        assert board.plan_tasks([spec])[0]["status"] == "todo"
        board.take_task("codex", "T-1")
        revised = board.plan_tasks([{**spec, "title": "Revised"}])[0]
        assert (revised["title"], revised["status"]) == ("Revised", "in_progress")
        assert board.plan_tasks([{**spec, "status": "blocked"}])[0]["status"] == "blocked"


def test_claims_and_declarations_use_canonical_paths() -> None:
    with Board.open(":memory:") as board:
        task = board.plan_tasks([{"id": "T", "title": "Edit", "files": ["./src//a.py"]}])[0]
        assert task["touches"] == ["src/a.py"]
        win = board.claim_files("claude", ["src/a.py", "./src/sub/../a.py"], task_id="T")
        assert win["paths"] == ["src/a.py"]
        assert board.claim_files("codex", ["./src//a.py"])["holder"] == "claude"
        assert board.why("src//a.py")["current_claim"]["holder"] == "claude"
        assert board.release("claude", "./src/a.py")["released"] == ["src/a.py"]
        for bad in ("/src/a.py", "src/../../a.py", "../a.py"):
            with pytest.raises(ValueError, match="repository-relative"):
                board.claim_files("codex", [bad])
            with pytest.raises(ValueError, match="repository-relative"):
                board.plan_tasks([{"title": "Bad path", "touches": [bad]}])


def test_claims_in_older_stores_still_protect_file(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board, board._tx():
        board._conn.execute("""
            CREATE (:Agent {name: 'claude'})-[:CLAIMS {
                file_path: './a.py', expires_at: '2099', since: '2020'
            }]->(:File {path: './a.py'})
        """)
    with Board.open(store) as board:
        assert board.claim_files("codex", ["a.py"])["holder"] == "claude"
        assert board.why("a.py")["current_claim"]["holder"] == "claude"
        assert board.claim_files("claude", ["a.py"])["granted"]
        assert [c["path"] for c in board.board_snapshot()["claims"]] == ["a.py"]


def test_plan_tasks_rolls_back_batch_closing_dependency_cycle() -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "A", "title": "Original", "depends_on": ["B"]},
            {"id": "B", "title": "Existing"},
        ])
        before = board.board_snapshot()
        with pytest.raises(ValueError, match="Dependency cycle: A -> B -> C -> A"):
            board.plan_tasks([
                {"id": "A", "title": "Changed", "assigned_to": "new-agent", "touches": ["new.py"]},
                {"id": "B", "title": "Changed", "depends_on": ["C"]},
                {"id": "C", "title": "New", "depends_on": ["A"]},
            ])
        after = board.board_snapshot()
        for key in ("tasks", "agents", "files"):
            assert after[key] == before[key]


@pytest.mark.parametrize("original_task", ["T-3", None])
def test_record_commit_replay_preserves_original_record(tmp_path, original_task):
    with Board.open(tmp_path / "board") as board:
        board.plan_tasks([{"id": "T-3", "title": "API"}, {"id": "T-4", "title": "CLI"}])
        original = board.record_commit("6693e33", "API", ["api.py"], original_task, agent="opencode")
        before = board.board_snapshot()
        replay = board.record_commit("6693e33", "CLI", ["cli.py"], "T-4", agent="codex", source="history")
        assert replay == original
        after = board.board_snapshot()
        assert (after["commits"], after["files"], after["event_count"]) == (
            before["commits"], before["files"], before["event_count"],
        )
        events = [e for e in board.list_events()["events"] if e["kind"] == "commit"]
        assert [e["agent"] for e in events] == ["opencode"]
