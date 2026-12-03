"""Check the two recorded LinkShelf runs against their Git logs and Relate stores."""

import json
import re
from pathlib import Path

from agentboard.store import Board

DEMO = Path(__file__).resolve().parents[1] / "demo"
AGENTS = {"antigravity", "codex", "opencode"}
DAY_ONE_MENTIONS = {
    "D-1298acfa": {"D-35ea096c", "D-d21730f7"},
    "D-86a19410": {"D-7b1366d2"},
    "D-28da57ee": {"D-b6994e22", "D-d21730f7"},
    "D-0744aed0": set(),
    "D-a0cec4a7": {"D-18a505db"},
}


def git_tasks(directory):
    """Map Git revisions to the task in the subject (None for the skeleton)."""
    revisions = {}
    for line in (directory / "commits.txt").read_text().splitlines():
        sha, author, subject = line.split(" ", 2)
        match = re.match(r"\[(T-\d+)\]", subject)
        if match:
            assert author in AGENTS, line
        else:
            assert author == "setup" and subject == "chore: empty linkshelf skeleton", line
        revisions[sha] = match[1] if match else None
    return revisions


def verify_run8():
    directory = DEMO / "realrun"
    with Board.open(directory / "board", read_only=True) as board:
        snapshot = board.board_snapshot()
    git = git_tasks(directory)
    expected = {(sha, task) for sha, task in git.items() if task}
    actual = set()
    for row in snapshot["commits"]:
        # This older Git log has seven-digit prefixes. Resolve each stored SHA uniquely.
        matches = [sha for sha in git if row["sha"].startswith(sha)]
        assert len(matches) == 1, row
        actual.add((matches[0], row["task_id"]))

    assert len(expected) == 7
    assert expected - actual == {("6693e33", "T-3")}, expected - actual
    assert actual - expected == {("1804e0d", "T-3")}, actual - expected
    distinct = {sha for sha, _ in actual}
    assert len(distinct) == 6
    assert len({row["sha"] for row in snapshot["commits"]}) == 7
    assert len(snapshot["tasks"]) == 7 and all(t["status"] == "done" for t in snapshot["tasks"])
    assert len(snapshot["decisions"]) == 4
    assert len({row["sha"] for row in snapshot["commits"] if row["sha"].startswith("38affc7")}) == 2
    print(f"Run 8: 7 tasks done, 4 decisions, {len(distinct)}/{len(expected)} distinct task commits recorded.")
    print("  Missing 6693e33. 1804e0d links to T-3 and T-4. 38affc7 appears in short and full form.")


def verify_two_days():
    directory = DEMO / "day2"
    with Board.open(directory / "board", read_only=True) as board:
        snapshot = board.board_snapshot()
        impact = board.impact("linkshelf/store.py")
        decision_edges = board.read_query(
            "MATCH (a:Decision)-[r]->(b:Decision) RETURN a.id AS newer, type(r) AS kind, b.id AS older"
        )["rows"]

    git = git_tasks(directory)
    expected = set(git.items())
    assert len(expected) == 14 and list(git.values()).count(None) == 1
    actual = {(c["sha"], c["task_id"]) for c in snapshot["commits"]}
    assert actual == expected, actual ^ expected
    assert decision_edges == [{"newer": "D-7c54ba19", "kind": "SUPERSEDES", "older": "D-2c6978e3"}]
    tasks = {t["id"]: t for t in snapshot["tasks"]}
    assert set(tasks) == {f"T-{n}" for n in range(1, 13)}
    decisions = snapshot["decisions"]
    assert len(decisions) == 12
    assert all(len(d["about_tasks"]) == 1 and d["about_tasks"][0] in tasks for d in decisions)
    times = json.loads((directory / "timing.json").read_text())
    by_run = {}
    for run, numbers, counts in [(13, range(1, 8), (7, 8, 7, 1, 713)), (14, range(8, 13), (5, 5, 5, 0, 720))]:
        ids = {f"T-{n}" for n in numbers}
        assert all(tasks[t]["status"] == "done" for t in ids)
        agents = {tasks[t]["assigned_to"] for t in ids}
        assert agents == AGENTS
        commits = {sha for sha, task in actual if task in ids}
        by_run[run] = {d["id"]: d for d in decisions if d["about_tasks"][0] in ids}
        superseded = sum(not d["active"] for d in by_run[run].values())
        elapsed = times[f"t{run}_done"] - times[f"t{run}_agents"]
        observed = len(ids), len(commits), len(by_run[run]), superseded, elapsed
        assert observed == counts, (run, observed)
        print(f"Run {run}: {len(agents)} agents, {len(ids)} tasks done, {len(commits)} distinct task-linked commits, "
              f"{len(by_run[run])} decisions, {superseded} superseded, {elapsed} s (~{elapsed / 60:.0f} min).")

    mentions = {}
    for decision_id, decision in by_run[14].items():
        ids = set(re.findall(r"\bD-[0-9a-f]{8}\b", decision["rationale"]))
        mentions[decision_id] = ids & by_run[13].keys()
        if decision_id == "D-0744aed0":
            assert ids == {"D-1298acfa", "D-28da57ee", "D-86a19410"}
    assert mentions == DAY_ONE_MENTIONS, mentions
    print("Combined: 12 tasks done, 13 task-linked commits plus 1 setup commit, 12 decisions, 1 superseded.")
    print(f"Day-two rationales mentioning day-one IDs: {sum(bool(v) for v in mentions.values())}/{len(mentions)}.")
    for decision_id, refs in mentions.items():
        print(f"  {decision_id}: {', '.join(sorted(refs)) or 'none (mentions only day-two IDs)'}")
    print("Decision-to-decision edges: D-7c54ba19 SUPERSEDES D-2c6978e3 (run 13).")
    assert impact["status"] == "ok" and len(impact["dependents"]) == 36
    print(f"Run 14 final checkpoint: {len(impact['dependents'])} dependents of linkshelf/store.py.")


if __name__ == "__main__":
    verify_run8()
    verify_two_days()
