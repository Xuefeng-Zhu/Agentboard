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
