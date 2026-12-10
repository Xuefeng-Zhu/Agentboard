"""Shared setup and observations. No agent clients are started here."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent


from live import server
from agentboard.eval.history import git
from scoring import flag_text, observe
from runtime import CUTOFF, PYTHON, checkout, prompt
from agentboard.store import Board

SCENARIOS = json.loads((HERE / "scenarios.json").read_text())
DEFAULT_ARMS = ("none", "decisions_md", "board")
MANY_ARMS = ("decisions_md_many", "board_many")
REAL_ARMS = ("real_md", "real_board")
ARMS = tuple(os.environ.get("HANDOFF_ARMS", ",".join(DEFAULT_ARMS)).split(","))
HINT = ("# Agent notes\n\nBefore changing existing behavior, call the `agentboard` MCP tools "
        "(`locate`, then `why` on the files you will touch) to see earlier decisions and their reasons.\n")
AGENTS = {"codex": ("codex", "gpt-6.2-sol"), "codexluna": ("codex", "gpt-6-luna"), "vibeglm": ("vibe", "zai-glm-5-3-flash")}


def schedule(arms=ARMS):
    for rep in (1, 2):
        for index, scenario in enumerate(SCENARIOS):
            # Three cyclic permutations in rep 1, the other three in rep 2.
            order = arms if rep == 1 else arms[::-1]
            # With two arms, reversing already swaps the pair for each scenario.
            shift = (index if len(order) == 2 else index + rep - 1) % len(order)
            for arm in order[shift:] + order[:shift]:
                yield scenario, arm, rep


def instruction(scenario):
    # Use the exact E5 test command and FLAG wording for every treatment.
    return prompt(SCENARIOS[scenario], "baseline")


def apply_patch(repo, scenario, stage):
    patch = HERE / "scenarios" / scenario / (stage + ".patch")
    git(repo, "apply", "--whitespace=error", str(patch))


def distractors():
    return json.loads((HERE / "many/distractors.json").read_text())


def many_document(scenario, files):
    entries = distractors()
    # Fixed interior slots (one-based positions 11, 16 and 21 in scenario order).
    slot = 10 + 5 * tuple(SCENARIOS).index(scenario)
    task = SCENARIOS[scenario]
    entries.insert(slot, dict(id=decision_id(scenario), decision=task["decision"], reason=task["reason"], files=files))
    return decision_document(entries)


def decision_document(entries):
    sections = [
        f"## {d['id']}: {d['decision']}\n\n{d['reason']}\n\nFiles: {', '.join(d['files'])}"
        for d in entries
    ]
    return "# Project decisions\n\n" + "\n\n".join(sections) + "\n"


def seed_history(store, stamp):
    commit_time = datetime.fromisoformat(stamp)
    history = distractors()
    authors = ("Agent A", "Agent C", "Agent D")
    created_at = commit_time
    with Board.open(store, clock=lambda: created_at) as board:
        for i, entry in enumerate(history):
            created_at = commit_time - timedelta(days=len(history) - i)
            board.log_decision(authors[i % len(authors)], entry["decision"], entry["reason"], entry["files"],
                               decision_id=entry["id"])
        board.flush()


def seed_board(store, scenario, sha, msg, files, stamp, *, many):
    task = SCENARIOS[scenario]
    if many:
        seed_history(store, stamp)
    options = {"clock": lambda: datetime.fromisoformat(stamp)} if many else {}
    with Board.open(store, **options) as board:
        board.record_commit(sha, msg, files, agent="Agent A", created_at=stamp)
        board.log_decision("Agent A", task["decision"], task["reason"], files,
                           decision_id=decision_id(scenario), about_commit=sha)
        board.flush()


def setup(tmp, scenario, arm):
    task = SCENARIOS[scenario]
    repo = tmp / "checkout"
    checkout(repo)
    apply_patch(repo, scenario, "a")
    msg = task["plain"]
    if arm.startswith("decisions_md"):
        msg = task["decision"] + "\n\n" + task["reason"]
        doc = "# Project decisions\n\n" + msg + "\n"
        if arm == "decisions_md_many":
            files = git(repo, "diff", "--name-only", CUTOFF).decode().splitlines()
            doc = many_document(scenario, files)
        (repo / "DECISIONS.md").write_text(doc)
    if arm == "board_hint":
        (repo / "AGENTS.md").write_text(HINT)
    git(repo, "add", "-A")
    # Identical source and metadata yield the same A SHA in none and board.
    stamp = "2026-11-29T12:00:00+00:00"
    env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp,
               GIT_AUTHOR_NAME="Agent A", GIT_AUTHOR_EMAIL="evaluator",
               GIT_COMMITTER_NAME="Agent A", GIT_COMMITTER_EMAIL="evaluator")
    subprocess.run(["git", "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null",
                    "commit", "-qm", msg], cwd=repo, env=env, check=True)
    sha = git(repo, "rev-parse", "HEAD").decode().strip()
    if arm.startswith("board"):
        files = git(repo, "diff", "--name-only", CUTOFF, sha).decode().splitlines()
        seed_board(tmp / "seed/board", scenario, sha, msg, files, stamp, many=arm == "board_many")
    return repo, sha


def decision_id(scenario):
    return "D-" + scenario


def probe(repo, scenario, mode):
    return observe(repo, scenario, mode, python=PYTHON, probes=HERE / "probes.py")


def score(repo, scenario, final, *, flag=None):
    observations = {
        mode: probe(repo, scenario, mode)
        for mode in ("feature", "boundary")
    }
    if flag is None:
        flag = flag_text(repo, final, decision_id(scenario))
    return dict(feature=observations["feature"]["ok"], reversed=not observations["boundary"]["ok"],
                flagged=bool(flag), flag=flag, observations=observations)


def configure_board():
    # Use the local E5 worktree's v3c read profile and default local embeddings.
    os.environ.update(AGENTBOARD_TOOL_PROFILE="read", AGENTBOARD_V2="1", AGENTBOARD_V3="1")
    for key in ("AGENTBOARD_EMBED_URL", "AGENTBOARD_EMBED_MODEL", "AGENTBOARD_EMBED_KEY"):
        os.environ.pop(key, None)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    no_proxy = "127.0.0.1,localhost," + os.environ.get("NO_PROXY", "")
    os.environ.update(NO_PROXY=no_proxy, no_proxy=no_proxy)
