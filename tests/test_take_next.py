"""Scheduling, file ownership and rollback on the shared coordination graph."""

import asyncio
from pathlib import Path

import pytest

from agentboard.db_thread import DBWorker
from agentboard.store import Board


def test_take_next_ranks_distinct_transitive_dependents() -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "A", "title": "Two direct dependents"},
            {"id": "A1", "title": "First", "depends_on": ["A"]},
            {"id": "A2", "title": "Second", "depends_on": ["A"]},
            {"id": "B", "title": "Root", "depends_on": ["base"], "files": ["./src//b.py"]},
            {"id": "B1", "title": "Left", "depends_on": ["B"]},
            {"id": "B2", "title": "Right", "depends_on": ["B"]},
            {"id": "B3", "title": "Join", "depends_on": ["B1", "B2"]},
            {"id": "base", "title": "Base", "status": "done", "assigned_to": "codex"},
            {"id": "busy", "title": "Other work", "status": "in_progress", "assigned_to": "claude"},
        ])
        result = board.take_next("codex")
        assert result["task"]["id"] == "B"
        assert result["resumed"] is False
        assert result["unblocks"] == ["B1", "B2", "B3"]
        assert result["claimed_files"] == ["src/b.py"]
        assert "base done" in result["reason"]
        assert {"id": "B3", "why": "waiting on B1, B2"} in result["skipped"]
        event = board.list_events()["events"][-1]
        assert (event["kind"], event["summary"]) == ("take_next", result["reason"])
        assert board.complete_task("B")["released_claims"] == ["src/b.py"]


def test_take_next_resumes_handoff_and_claims_available_files() -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "todo", "title": "Ready work"},
            {"id": "T-5", "title": "Finish work", "touches": ["free", "transferred", "busy"]},
        ])
        board.take_task("sender", "T-5")
        board.claim_files("sender", ["transferred"])
        board.claim_files("other", ["busy"])
        board.handoff("sender", "receiver")

        result = board.take_next("receiver")
        assert result["resumed"] is True
        assert result["task"]["id"] == "T-5"
        assert result["task"]["assigned_to"] == "receiver"
        assert result["task"]["status"] == "in_progress"
        assert "resum" in result["reason"].lower()
        assert result["claimed_files"] == ["free", "transferred"]
        assert result["skipped"] == [{"id": "T-5", "why": "files claimed by other: busy"}]
        claims = board.board_snapshot()["claims"]
        assert [(c["path"], c["agent"], c["task_id"]) for c in claims] == [
            ("busy", "other", None), ("free", "receiver", "T-5"), ("transferred", "receiver", "T-5"),
        ]
        event = board.list_events()["events"][-1]
        assert (event["kind"], event["summary"]) == ("take_next", result["reason"])


def test_take_next_resumes_oldest_assignment_then_lowest_id() -> None:
    with Board.open(":memory:") as board:
        for task_id, date in [("A", "2026-01-02"), ("C", "2026-01-01"), ("B", "2026-01-01")]:
            board.plan_tasks([{
                "id": task_id, "title": task_id, "created_at": date,
                "status": "in_progress", "assigned_to": "receiver",
            }])
        assert board.take_next("receiver")["task"]["id"] == "B"


def test_take_next_skips_conflicts_and_renews_available_claims() -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "A", "title": "Busy file", "files": ["./src//x.py"]},
            {"id": "B", "title": "Work", "assigned_to": "claude", "touches": ["expired", "mine"]},
        ])
        board.claim_files("codex", ["src/x.py"])
        board.claim_files("codex", ["expired"], ttl_minutes=-1)
        board.claim_files("claude", ["mine"])
        result = board.take_next("claude", files_hint=["./extra", "mine"])
        assert result["task"]["id"] == "B"
        assert result["skipped"] == [{"id": "A", "why": "files claimed by codex: src/x.py"}]
        assert result["claimed_files"] == ["expired", "extra", "mine"]
        assert board.complete_task("B")["released_claims"] == result["claimed_files"]
        assert [c["path"] for c in board.board_snapshot()["claims"]] == ["src/x.py"]


def test_take_next_when_nothing_is_ready() -> None:
    with Board.open(":memory:") as board:
        assert board.take_next("codex")["task"] is None
        board.plan_tasks([
            {"id": "work", "title": "Not ready", "depends_on": ["busy"]},
            {"id": "busy", "title": "In progress", "status": "in_progress"},
            {"id": "blocked", "title": "Blocked", "status": "blocked"},
            {"id": "done", "title": "Done", "status": "done"},
            {"id": "other", "title": "Someone else's task", "assigned_to": "claude"},
        ])
        result = board.take_next("codex")
        assert result["task"] is None
        assert result["skipped"] == [{"id": "work", "why": "waiting on busy"}]
        assert board.list_events()["events"][-1]["summary"] == result["reason"]


def test_two_agents_take_different_tasks_in_id_order(tmp_path: Path) -> None:
    async def run() -> None:
        async with DBWorker(tmp_path / "board") as worker:
            await worker.acall("plan_tasks", [
                {"id": "T-2", "title": "Second", "files": ["two"]},
                {"id": "T-1", "title": "First", "files": ["one"]},
            ])
            first, second = await asyncio.gather(
                worker.acall("take_next", "claude"), worker.acall("take_next", "codex")
            )
            assert [first["task"]["id"], second["task"]["id"]] == ["T-1", "T-2"]
            snapshot = await worker.acall("board_snapshot")
            assert [(t["assigned_to"], t["status"]) for t in snapshot["tasks"]] == [
                ("claude", "in_progress"), ("codex", "in_progress")
            ]
            assert [(c["path"], c["agent"]) for c in snapshot["claims"]] == [
                ("one", "claude"), ("two", "codex")
            ]

    asyncio.run(run())


def test_take_next_rolls_back_lost_claim_and_tries_next(monkeypatch: pytest.MonkeyPatch) -> None:
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "A", "title": "First choice", "touches": ["a", "b"]},
            {"id": "B", "title": "Second choice", "touches": ["c"]},
        ])
        write_claims = board._write_claims

        def colliding_claim(agent, task_id, paths, since, expires):
            write_claims(agent, task_id, paths, since, expires)
            if task_id == "A":
                # Force the real uniqueness constraint to fail after assignment and file writes.
                board._conn.execute("""
                    MATCH (f:File {path: 'b'})
                    CREATE (:Agent {name: 'other'})-[:CLAIMS {file_path: 'b'}]->(f)
                """)

        monkeypatch.setattr(board, "_write_claims", colliding_claim)
        assert board.take_next("codex")["task"]["id"] == "B"
        snap = board.board_snapshot()
        assert snap["tasks"][0]["status"] == "todo"
        assert snap["tasks"][0]["assigned_to"] is None
        assert [c["path"] for c in snap["claims"]] == ["c"]
        assert len(board.list_events()["events"]) == 1
