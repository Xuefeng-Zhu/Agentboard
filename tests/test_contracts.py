"""Cross-file contract reporting through task declarations."""

from pathlib import Path

import pytest

from agentboard.store import Board

API = "GET /api/bookmarks"


@pytest.fixture
def board():
    with Board.open(":memory:") as board:
        board.plan_tasks([
            {"id": "UI", "title": "Render bookmarks", "touches": ["ui.js"]},
            {"id": "API", "title": "List bookmarks", "touches": ["api.py"]},
            {"id": "META", "title": "Add response metadata"},
        ])
        yield board


def test_contract_mismatch_and_resolution(board: Board) -> None:
    assert board.claim_files("frontend", ["ui.js"], "UI")["granted"]
    assert board.claim_files("backend", ["api.py"], "API")["granted"]
    board.declare_interface("backend", "API", API, provides=["bookmarks[]", "count"])
    declaration = board.declare_interface(
        "frontend", "UI", API, requires=["items[].url", "count", "items[]"],
    )
    expected = [{
        "interface": API, "status": "mismatch", "missing": ["items[]", "items[].url"],
        "consumer_task": "UI", "consumer_agent": "frontend", "provider_tasks": ["API"],
        "provider_agents": ["backend"], "path": ["UI", API, "API"],
    }]
    assert declaration["conflicts"] == board.contract_conflicts(API) == expected
    assert board.contract_conflicts("POST /api/bookmarks") == []
    assert board.board_snapshot()["contract_conflicts"] == expected
    for agent, path in [("frontend", "ui.js"), ("backend", "api.py")]:
        assert board.whats_blocking_me(agent)["contract_conflicts"] == expected
        assert board.why(path)["contract_conflicts"] == expected
    assert board.whats_blocking_me("unrelated")["contract_conflicts"] == []

    fixed = board.declare_interface("backend", "API", API, provides=["items[]", "items[].url", "count"])
    assert fixed["conflicts"] == board.contract_conflicts() == []
    assert fixed["resolved_conflicts"] == expected
    snap = board.board_snapshot()
    assert snap["contract_conflicts"] == []
    interface, = snap["interfaces"]
    assert interface["name"] == API
    provider, consumer = interface["declarations"]
    assert (provider["kind"], provider["task_id"], provider["fields"]) == (
        "PROVIDES", "API", ["items[]", "items[].url", "count"],
    )
    assert provider["at"] and consumer["at"]
    assert (consumer["kind"], consumer["agent"]) == ("REQUIRES", "frontend")
    event = board.list_events()["events"][-1]
    assert event["kind"] == "contract" and event["details"]["resolved_conflicts"] == expected


def test_missing_provider_and_fields_from_multiple_providers(board: Board) -> None:
    result = board.declare_interface("frontend", "UI", API, requires=["items[]", "count"])
    conflict, = result["conflicts"]
    assert conflict["status"] == "no_provider"
    assert conflict["provider_tasks"] == conflict["provider_agents"] == []
    assert conflict["missing"] == ["count", "items[]"]
    assert conflict["path"] == ["UI", API]
    change = board.declare_interface("backend", "API", API, provides=["items[]"])
    assert change["resolved_conflicts"] == [conflict]
    assert change["conflicts"][0]["missing"] == ["count"]
    assert not board.declare_interface("metadata", "META", API, provides=["count"])["conflicts"]

    # An empty declaration replaces this provider's fields but retains the provider.
    changed = board.declare_interface("backend", "API", API, provides=[])
    mismatch, = changed["conflicts"]
    assert mismatch["status"] == "mismatch" and mismatch["missing"] == ["items[]"]
    assert list(zip(mismatch["provider_tasks"], mismatch["provider_agents"])) == [
        ("API", "backend"), ("META", "metadata"),
    ]
    assert mismatch["path"] == ["UI", API, "API"]
    assert board.whats_blocking_me("metadata")["contract_conflicts"] == [mismatch]


def test_declaration_keeps_omitted_role_across_reopen(tmp_path: Path) -> None:
    with Board.open(tmp_path / "board") as board:
        board.plan_tasks([{"id": "A", "title": "Adapter"}])
        board.declare_interface("dev", "A", API, provides=["old"], requires=["new"])
        assert board.declare_interface("dev", "A", API, provides=["new"])["resolved_conflicts"]
    with Board.open(tmp_path / "board", read_only=True) as board:
        assert board.contract_conflicts() == []
        assert len(board.board_snapshot()["interfaces"][0]["declarations"]) == 2


def test_unknown_task_leaves_no_declaration_or_event(board: Board) -> None:
    denied = board.declare_interface("guest", "unknown", API, requires=["items[]"])
    assert not denied["ok"] and denied["reason"] == "task_not_found"
    assert board.board_snapshot()["interfaces"] == []
    assert board.list_events()["count"] == 0


def test_requirements_are_grouped_by_consumer_and_interface(board: Board) -> None:
    other = "readSettings()"
    board.declare_interface("backend", "API", API, provides=["count"])
    board.declare_interface("frontend", "UI", API, requires=["count", "items[]"])
    board.declare_interface("metadata", "META", API, requires=["etag"])
    board.declare_interface("frontend", "UI", other, requires=["locale"])
    update = board.declare_interface("backend", "API", API, provides=["count", "etag"])
    assert [c["consumer_task"] for c in update["resolved_conflicts"]] == ["META"]
    assert [(c["interface"], c["missing"]) for c in board.contract_conflicts()] == [
        (API, ["items[]"]), (other, ["locale"]),
    ]
