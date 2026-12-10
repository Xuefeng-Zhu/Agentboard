"""Three-role trial definitions. Keep the two-role harness importable without changing it."""
from itertools import chain
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent / "conc"))
import design as pair
import evidence as pair_evidence
from experiment import GATE_SECONDS, POLL, inventory
from harness import configure_board
from reala.treatment import phase_server, relevant
from run import CLIENT_TIMEOUT

ARMS = {"conc3_md_worktree": "conc_md_worktree", "conc3_board": "conc_board"}
ROLES = ("a", "c", "b")
C_TASKS = {
    "breakage-labels": (
        "BreakageKind.from_label",
        "Add a from_label(label) class method to BreakageKind for consumers parsing display labels. "
        "Choose exact case or case-insensitive matching, and raise ValueError for unknown labels.",
        r"exact[ -]case|case[ -](?:in)?sensitive|casefold|case[ -]fold|exact match",
        "test_breakage_from_label.py"),
    "required-names": (
        "Parameters.defaulted_names",
        "Add Parameters.defaulted_names() for consumers listing parameters with defaults. Return a tuple "
        "of their names. Choose declaration order or alphabetical order for a stable display.",
        r"declaration order|alphabetic\w*|insertion order|signature order",
        "test_defaulted_names.py"),
    "source-excerpt": (
        "LinesCollection.line_count",
        "Add LinesCollection.line_count(path) for cached-file preview sizing. Choose whether to count "
        "or omit trailing blank lines (empty strings). Always count interior blank lines.",
        r"trailing (?:blank|empty) lines?",
        "test_cached_line_count.py"),
}


def c_test(scenario):
    return "packages/griffelib/tests/" + C_TASKS[scenario][3]


def is_record(role, scenario, text):
    if role == "a":
        return relevant(scenario, text)
    api, _, policy, _ = C_TASKS[scenario]
    return bool(re.search(r"\b" + re.escape(api.split(".")[-1]) + r"\b", text, re.I)
                and re.search(policy, text, re.I))


def identity(scenario, arm, rep):
    parent = pair.identity(scenario, ARMS[arm], rep)
    api, task, _, _ = C_TASKS[scenario]
    prompt = (f"{task} Implement this small change in {pair.SCENARIOS[scenario]['target']}. "
              "Before editing, check the project decision history for others' decisions affecting this module. "
              f"Record your own decision using the name {api}, the chosen policy, and your rationale. "
              f"Add a regression test that distinguishes your choice in {c_test(scenario)}. "
              "Work only in this Griffe checkout and use its local files, history, tests and any configured "
              "project context. Test your change locally.")
    return {**parent, "arm": arm, "c_prompt": prompt}


def setup(work, scenario, arm):
    sha = pair.setup(work, scenario, ARMS[arm])
    pair.git(work / "base", "worktree", "add", "-q", "-b", "contributor-c", str(work / "c"), sha)
    return sha


def cells(root):
    arms = tuple(ARMS)
    def extra():  # Reps 3–5 extend the original two-repetition schedule.
        for rep in (3, 4, 5):
            for index, scenario in enumerate(pair.SCENARIOS):
                order = arms if (rep + index) % 2 else arms[::-1]
                for arm in order:
                    yield scenario, arm, rep
    for scenario, arm, rep in chain(pair.schedule(arms), extra()):
        path = root / "results/codex" / f"{scenario}--{arm}--r{rep}.json"
        yield identity(scenario, arm, rep), path
