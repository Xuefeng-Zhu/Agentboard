"""Agent leases and scheduled recovery with a controllable UTC clock."""

from datetime import datetime, timedelta, timezone

import pytest

from agentboard.store import Board, fmt_ts


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


def test_named_calls_renew_lease_even_without_work():
    clock = Clock()
    with Board.open(":memory:", clock=clock) as board:
        board.register_agent("a")
        for call in (
            lambda: board.heartbeat("a"),
            lambda: board.take_next("a"),
            lambda: board.claim_files("a", []),
            lambda: board.release("a"),
            lambda: board.whats_blocking_me("a"),
            lambda: board.log_decision("a", "Format", "Compatibility"),
            lambda: board.impact("missing.py", agent="a"),
            lambda: board.declare_interface("a", "missing", "API", provides=[]),
        ):
            clock.advance(seconds=601)
            assert board.board_snapshot()["agents"][0]["stale"]
            call()
            agent = board.board_snapshot()["agents"][0]
            assert agent["last_seen"] == fmt_ts(clock())
            assert agent["stale"] is False


def test_lease_configuration_and_exact_boundary(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setenv("AGENTBOARD_LEASE_SECONDS", "45")
    with Board.open(":memory:", clock=clock) as board:
        assert board.lease_seconds == 45

    with Board.open(tmp_path / "board", clock=clock, lease_seconds=10) as writer:
        writer.heartbeat("a")
        clock.advance(seconds=10)
        assert not writer.board_snapshot()["agents"][0]["stale"]
        clock.advance(microseconds=1)
        with Board.open(tmp_path / "board", clock=clock, read_only=True) as reader:
            assert reader.board_snapshot()["agents"][0]["stale"]
        assert writer.board_snapshot()["agents"][0]["stale"]

    with pytest.raises(ValueError, match="non-negative"):
        Board.open(":memory:", lease_seconds=-1)


def test_existing_agents_get_one_lease_on_upgrade(tmp_path):
    clock = Clock()
    path = tmp_path / "board"
    with Board.open(path, clock=clock) as board, board._tx():
        board._conn.execute("CREATE (:Agent {name: 'legacy'})")
    with Board.open(path, clock=clock) as upgraded:
        assert upgraded.board_snapshot()["agents"][0]["last_seen"] == fmt_ts(clock())
    clock.advance(seconds=601)
    with Board.open(path, clock=clock) as reopened:
        assert reopened.board_snapshot()["agents"][0]["stale"]


def test_take_next_reclaims_only_stale_work_and_keeps_history():
    clock = Clock()
    with Board.open(":memory:", clock=clock, lease_seconds=60) as board:
        board.plan_tasks([
            {"id": "A", "title": "Recover me", "touches": ["a.py"]},
            {"id": "B", "title": "Live work", "touches": ["b.py"]},
            {"id": "C", "title": "Finished", "status": "done", "assigned_to": "lost"},
        ])
        board.take_next("lost")
        board.claim_files("lost", ["scratch"])
        clock.advance(seconds=1)
        board.take_next("live")
        clock.advance(seconds=60)
        picked = board.take_next("replacement")
        assert picked["task"]["id"] == "A"
        assert picked["reclaimed_from"] == "lost"
        assert picked["idle_seconds"] == 61
        snap = board.board_snapshot()
        assert [(t["status"], t["assigned_to"]) for t in snap["tasks"]] == [
            ("in_progress", "replacement"), ("in_progress", "live"), ("done", "lost"),
        ]
        assert [(c["path"], c["agent"]) for c in snap["claims"]] == [
            ("a.py", "replacement"), ("b.py", "live"),
        ]
        events = [e for e in board.list_events()["events"] if e["kind"] == "reclaim"]
        assert [e["details"] for e in events] == [{
            "previous_owner": "lost", "idle_seconds": 61,
            "task_ids": ["A"], "paths": ["a.py", "scratch"],
        }]
        assert board.take_next("lost")["task"] is None
        assert not next(a for a in board.board_snapshot()["agents"] if a["name"] == "lost")["stale"]
        assert "reclaimed_from" not in board.take_next("replacement")


def test_targeted_reclaim_survives_reopen_and_includes_claim_only_owner(tmp_path):
    clock = Clock()
    path = tmp_path / "board"
    with Board.open(path, clock=clock) as board:
        board.plan_tasks([{"id": "work", "title": "Work"}])
        board.take_next("old")
        board.claim_files("other", ["extra"])
        clock.advance(seconds=600)
        assert board.reclaim_stale() == {"reclaimed": []}
        clock.advance(seconds=1)
        assert board.reclaim_stale("old")["reclaimed"][0]["task_ids"] == ["work"]
        assert board.reclaim_stale("old") == {"reclaimed": []}
        assert [c["agent"] for c in board.board_snapshot()["claims"]] == ["other"]
        assert board.reclaim_stale()["reclaimed"][0]["paths"] == ["extra"]
    with Board.open(path, clock=clock) as board:
        picked = board.take_next("new")
        assert picked["reclaimed_from"] == "old"
        assert picked["idle_seconds"] == 601
        assert picked["resumed"] is False


def test_owner_can_renew_before_reclaim():
    clock = Clock()
    with Board.open(":memory:", clock=clock) as board:
        board.plan_tasks([{"id": "A", "title": "Work", "files": ["a"]}])
        board.take_next("owner")
        clock.advance(seconds=601)
        assert board.take_next("owner")["resumed"]
        assert board.reclaim_stale("owner") == {"reclaimed": []}
        assert board.take_next("other")["task"] is None


def test_viewing_filtered_impact_and_ingesting_git_history_dont_renew_owner():
    clock = Clock()
    with Board.open(":memory:", clock=clock) as board:
        board.take_next("old")
        clock.advance(seconds=601)
        board.inspect_impact("missing", agent="old")
        board.record_commit("abcdef0", "Catch up", [], agent="old", source="hook")
        assert board.board_snapshot()["agents"][0]["stale"]
        board.record_commit("abcdef0", "Catch up", [], agent="old")
        assert not board.board_snapshot()["agents"][0]["stale"]
