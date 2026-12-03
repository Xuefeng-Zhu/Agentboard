"""Discrete-event replay. Only the scorer sees confirmation data."""

import random
from datetime import UTC, datetime
from itertools import combinations

from agentboard.embeddings import HashEmbedder
from agentboard.store import Board

ARMS = ("git", "locks", "full", "no_deps", "no_impact")


def new_board():
    # Logical time changes the simulated schedule, never the TTL of a real claim.
    return Board.open(":memory:", embedder=HashEmbedder(), lease_seconds=0,
                      clock=lambda: datetime(2024, 1, 1, tzinfo=UTC))


def scenario(tasks, seed):
    rng = random.Random(seed)
    priority = list(range(len(tasks)))
    rng.shuffle(priority)
    durations = [rng.randint(1, 4) for _ in tasks]
    return priority, durations


def schedule(board, arm, tasks, deps, priority, durations, k):
    """Return [agent, acquisition, edit start, finish] per task in real commit order."""
    using_board = arm in ("full", "no_deps", "no_impact")
    task_ids = [str(priority.index(i)) for i in range(len(tasks))]
    if using_board:
        board.plan_tasks([
            dict(id=task_ids[i], title=task["sha"], files=task["files"],
                 depends_on=[task_ids[p] for p, q in deps if q == i and arm != "no_deps"])
            for i, task in enumerate(tasks)
        ])
    pending = priority.copy()
    live = {}
    trace = [None] * len(tasks)
    now = 0
    while pending or live:
        for agent, i in list(live.items()):
            if trace[i][3] == now:
                if using_board:
                    board.complete_task(task_ids[i])
                del live[agent]
        for agent in range(k):
            if agent in live or not pending:
                continue
            start = now
            if using_board:
                result = board.take_next(str(agent))
                if result["task"] is None:
                    # Every unassigned agent sees the same backlog and held claims.
                    break
                i = priority[int(result["task"]["id"])]
                if set(result["claimed_files"]) != set(tasks[i]["files"]):
                    raise AssertionError("scheduler admitted a partially claimed task")
                if arm != "no_impact":
                    # A compliant worker reserves the task, then waits for each one-hop warning.
                    for warning in result.get("warnings", []):
                        if warning["depth"] == 1:
                            other = live[int(warning["agent"])]
                            start = max(start, trace[other][3])
            elif arm == "locks":
                held = {p for j in live.values() for p in tasks[j]["files"]}
                i = next((j for j in pending if held.isdisjoint(tasks[j]["files"])), None)
                if i is None:
                    break
            else:
                i = pending[0]
            pending.remove(i)
            trace[i] = [agent, now, start, start + durations[i]]
            live[agent] = i
        if live:
            now = min(trace[i][3] for i in live.values())
        elif pending:
            raise AssertionError("scheduler deadlocked with unfinished work")
    if using_board:
        # Reset only simulation state on our private in-memory board; keep the source index.
        with board._tx():
            for label in ("Task", "Event", "Agent"):
                board._conn.execute(f"MATCH (n:{label}) DETACH DELETE n")
    return trace


def score(trace, k, deps, evidence):
    overlap = {(i, j) for i, j in combinations(range(len(trace)), 2)
               if max(trace[i][2], trace[j][2]) < min(trace[i][3], trace[j][3])}
    span = max(row[3] for row in trace)
    effort = sum(row[3] - row[2] for row in trace)
    return dict(direct=sum(tuple(e["pair"]) in overlap for e in evidence["direct"]),
                indirect=sum(tuple(e["pair"]) in overlap for e in evidence["indirect"]),
                violations=sum(trace[p][3] > trace[q][2] for p, q in deps),
                makespan=span, idle=k * span - effort, overlapping_pairs=len(overlap),
                warning_wait=sum(row[2] - row[1] for row in trace), throughput=len(trace) / span)
